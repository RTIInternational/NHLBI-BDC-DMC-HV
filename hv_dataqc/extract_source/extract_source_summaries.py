"""
extract_source_summaries.py — HV-DataQC Component 1

Summarize raw dbGaP phenotype TSV files for a single cohort and export an
aggregate-only JSON artifact.

Design:
  - ZERO dependency on HV transform YAML files — summarizes EVERY non-system
    column in each pht directory. This makes the exported JSON a permanent,
    stable artifact tied to the dbGaP study version, not to the YAML state.
  - Run inside the data enclave where raw TSVs live.
  - Only aggregate statistics leave the enclave — no individual rows.

Usage examples:
  # Summarize all columns in all pht directories under a root
  python extract_source_summaries.py \\
      --cohort SPIROMICS \\
      --source-root /data/enclave/spiromics/pheno/ \\
      --output-dir ./dataqc-runs/

  # Restrict to specific pht sub-directories
  python extract_source_summaries.py \\
      --cohort CARDIA \\
      --source-dirs /data/pht003099 /data/pht003100 \\
      --output-dir ./dataqc-runs/

  # Additional optional flags
  --visit-col VISIT      # column holding visit label (default: auto-detect)
  --participant-col SUBJECT_ID
  --phv-list phv001 phv002   # restrict to these specific PHV columns only
  --cache-dir /data/dbgap-cache/spiromics/  # resolve PHV IDs to names
  --output spiromics_source_custom.json
"""

from __future__ import annotations

import argparse
import gc
import gzip
import itertools
import logging
import math
import re
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import pandas as pd
import yaml

from hv_dataqc.hv_dataqc_common import (
    canonical_phv_id,
    categorical_stats,
    continuous_stats,
    load_phv_name_map as _shared_load_phv_name_map,
    load_phv_to_pht_map,
    dbgap_variable_type,
    write_json_atomic,
)
from hv_dataqc.compare.expr_eval import source_value_after_spec
from hv_dataqc.extract_source.scan_yaml_phv_pairs import (
    scan_yaml_for_data_phvs,
    scan_yaml_for_phv_pairs,
    scan_yaml_for_phvs,
    scan_yaml_for_value_rules,
)

# ---------------------------------------------------------------------------
# Logging helpers
# ---------------------------------------------------------------------------

_FMT = "%(asctime)s %(levelname)-8s %(message)s"
_DATEFMT = "%H:%M:%S"

log = logging.getLogger(__name__)
log.setLevel(logging.INFO)

# Console handler — added at module level so basic output is visible.
# Defaults to WARNING so the console stays readable (the per-PHT INFO lines —
# hundreds for a big cohort — flood the terminal). The full INFO log is still
# written to the run's log file via _add_file_logging. --verbose drops the
# console back to INFO/DEBUG. Progress is surfaced via log.warning() ticks so
# it shows even at the default console level.
_console_handler = logging.StreamHandler(sys.stdout)
_console_handler.setFormatter(logging.Formatter(_FMT, datefmt=_DATEFMT))
_console_handler.setLevel(logging.WARNING)
log.addHandler(_console_handler)
# Logger stays at INFO so the file handler captures full detail.
# Prevent propagation to root logger (avoids duplicate output)
log.propagate = False

_file_handler: logging.FileHandler | None = None

_DEFAULT_THRESHOLDS_PATH = Path(__file__).resolve().parents[1] / "compare" / "config" / "thresholds.yaml"


def _canonical_phv_id(raw_id: str) -> str:
    """Return canonical PHV accession: lower-case, version suffix stripped."""
    return canonical_phv_id(raw_id)


def _canonical_participant_id(value: Any) -> str:
    """Return a stable string key for participant-count unioning."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].lstrip("-").isdigit():
        return text[:-2]
    return text


def _write_json_atomic(path: Path, data: Any) -> None:
    """Write strict JSON via temp file then atomic replace."""
    write_json_atomic(path, data, ensure_ascii=True, default=str)


def load_source_extract_config(path: Path | None = None) -> dict[str, Any]:
    """Load source-extractor configuration from thresholds.yaml if available."""
    effective_path = path or _DEFAULT_THRESHOLDS_PATH
    if not effective_path.exists():
        return {}
    try:
        with effective_path.open("r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except yaml.YAMLError as exc:
        log.warning("Malformed thresholds config %s: %s", effective_path, exc)
        return {}


def _add_file_logging(log_path: Path) -> None:
    """Add a FileHandler to the module logger so log output is also written to *log_path*."""
    global _file_handler
    _file_handler = logging.FileHandler(log_path, encoding="utf-8")
    _file_handler.setFormatter(logging.Formatter(_FMT, datefmt=_DATEFMT))
    log.addHandler(_file_handler)


def _close_file_logging() -> None:
    """Flush and remove the FileHandler added by _add_file_logging."""
    global _file_handler
    if _file_handler is not None:
        _file_handler.flush()
        log.removeHandler(_file_handler)
        _file_handler.close()
        _file_handler = None


# ---------------------------------------------------------------------------
# Joint distribution helpers
# ---------------------------------------------------------------------------

def scope_columns_to_yaml_phvs(
    yaml_phvs: set[str], phv_name_map: dict[str, str]
) -> set[str]:
    """Resolve spec-referenced PHV accessions to lowercased source column names.

    Used to restrict variable summarization to only the columns the transform
    specs reference.  Both QAQC (which reads ``variables_by_pht`` through the
    spec crosswalk) and the spec-sourced S4 only look up spec PHVs, so dropping
    every other column is safe — and avoids summarizing tens of thousands of
    unused columns (FHS: ~90k columns -> a few hundred), which exhausts memory.

    Each PHV is resolved to its column name via *phv_name_map*, falling back to
    the PHV id itself when unresolved (mirroring the crosstab path's
    ``phv_name_map.get(phv, phv)``).  The joint-distribution crosstabs read the
    full DataFrame independently, so they are unaffected by this filter.
    """
    return {(phv_name_map.get(phv, phv)).lower() for phv in yaml_phvs}


def _normalize_dist_key(value: Any) -> str:
    """Normalize a pandas cell value to a consistent string key for crosstabs.

    Mirrors the key normalization used for individual variable distributions:
    float integers are stored as plain integer strings (``"1"`` not ``"1.0"``),
    and NaN / pandas NA values become the literal string ``"nan"``.
    """
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if value == int(value):
            return str(int(value))
    return str(value)


def _compute_joint_distributions(
    df: "pd.DataFrame",
    phv_pairs: list[tuple[str, str]],
    phv_name_map: dict[str, str],
) -> dict[str, dict]:
    """Compute pairwise crosstabs for PHV pairs present in *df*.

    For each ``(phv_a, phv_b)`` pair in *phv_pairs* (canonical alphabetical
    order), resolves the corresponding column names in *df* via *phv_name_map*
    (PHV accession → variable name), then falls back to trying the PHV ID
    itself as a column name (case-insensitive).  If both columns are present
    in *df*, computes ``df.groupby([col_a, col_b]).size()`` and stores the
    result as nested string-key dicts.

    Pairs where one or both PHVs have no matching column in the current
    DataFrame are silently skipped — this is the natural filter for cross-table
    pairs (the crosstab can only be computed when both variables live in the
    same physical TSV file).

    Storage format::

        {
            "<phv_a>+<phv_b>": {
                "<val_of_phv_a>": {
                    "<val_of_phv_b>": <count>,
                    ...
                },
                ...
            },
            ...
        }

    The pair key uses the same canonical ``sorted([phv_a, phv_b])`` ordering
    as ``scan_yaml_for_phv_pairs``, so the outer dict keys correspond to
    values of the alphabetically-smaller PHV.

    Parameters
    ----------
    df:
        DataFrame for a single PHT (all rows from one source TSV).
    phv_pairs:
        Canonical sorted PHV pairs from ``scan_yaml_for_phv_pairs``.
    phv_name_map:
        PHV accession → variable name from the dbGaP cache.

    Returns
    -------
    dict
        ``{pair_key: {outer_val: {inner_val: count}}}`` for pairs found in
        *df*.  Empty dict if no pairs are present in this table.
    """
    if not phv_pairs:
        return {}

    # Build a case-insensitive column lookup once per DataFrame
    col_lower_map = {c.lower(): c for c in df.columns}

    joint_dists: dict[str, dict] = {}
    skipped_unsafe = 0
    for phv_a, phv_b in phv_pairs:
        # phv_a < phv_b (canonical sorted order from scan_yaml_for_phv_pairs)
        # Resolve column name: prefer phv_name_map, fall back to PHV ID itself
        name_a = phv_name_map.get(phv_a, phv_a)
        name_b = phv_name_map.get(phv_b, phv_b)
        actual_a = col_lower_map.get(name_a.lower()) or col_lower_map.get(phv_a.lower())
        actual_b = col_lower_map.get(name_b.lower()) or col_lower_map.get(phv_b.lower())

        if actual_a is None or actual_b is None or actual_a == actual_b:
            # Not in this table — skip silently (cross-table pair or unmapped PHV)
            continue

        # Extra check to prevent quasi-identifier use. Extremely low risk of
        # reidentification, but excluding them is a simple and conservative
        # safeguard (see function docstring).
        if is_join_unsafe_column(name_a, actual_a, name_b, actual_b):
            skipped_unsafe += 1
            log.debug(
                "  Crosstab skipped (disclosure guard): %s × %s (%s × %s)",
                phv_a, phv_b, actual_a, actual_b,
            )
            continue

        try:
            cross = df.groupby([actual_a, actual_b], dropna=False).size()
            pair_dist: dict[str, dict[str, int]] = {}
            for (val_a, val_b), count in cross.items():
                k_a = _normalize_dist_key(val_a)
                k_b = _normalize_dist_key(val_b)
                # Accumulate: cells that differ only in dtype (1 and "1" when the
                # consent groups' copies of a table parse differently) share a key.
                inner = pair_dist.setdefault(k_a, {})
                inner[k_b] = inner.get(k_b, 0) + int(count)

            pair_key = f"{phv_a}+{phv_b}"
            joint_dists[pair_key] = pair_dist
            log.debug(
                "  Crosstab %s × %s (%s × %s): %d outer keys",
                phv_a, phv_b, actual_a, actual_b, len(pair_dist),
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("  Crosstab failed for %s × %s: %s", phv_a, phv_b, exc)

    if skipped_unsafe:
        log.info(
            "  Disclosure guard: excluded %d identifier/quasi-identifier pair(s) "
            "from joint distributions",
            skipped_unsafe,
        )

    return joint_dists


# ---------------------------------------------------------------------------
# System / metadata column detection
# ---------------------------------------------------------------------------

# Bare per-consent-group columns: a MULTI file's copy in each consent group can
# carry its own value here, so they are not part of a row's data identity.
_CONSENT_COLUMNS: frozenset[str] = frozenset({"consent", "consent_short_name"})

# These columns are never meaningful data variables
_SKIP_EXACT: frozenset[str] = _CONSENT_COLUMNS | frozenset(
    {
        "dbgap_subject_id",
        "subject_id",
        "topmed_subject_id",
        "sample_id",
        "sample.id",
        "shareid",
        "share_id",
        "individual_id",
        "indiv_id",
        "_source_file",
        "_pht",
        "_phs",
    }
)


def is_system_column(col: str) -> bool:
    """Return True if this column should be skipped (IDs, metadata, internals)."""
    canon = col.strip().lower()
    if canon in _SKIP_EXACT:
        return True
    if canon.startswith("_"):
        return True
    # Patterns that flag ID / provenance columns. share.?id / individual.?id
    if re.search(r"subject.?id|sample.?id|share.?id|individual.?id|indiv.?id|topmed_flag", canon):
        return True
    return False


# Column-name patterns for date / age quasi-identifiers. When such a column is
# one axis of a bivariate crosstab, individual cells can narrow to a single
# participant (a value paired with an exact date or age), so these columns are
# excluded from exported joint distributions. Extremely low risk of
# reidentification, but excluding them is a simple and conservative safeguard.
_QI_DATE_RE = re.compile(r"date|_dt$|\bdt$|visitdt|\bdob\b|birth", re.IGNORECASE)
# Words that contain "date" but never name a date. Each is removed before the
# date search, so a real date term elsewhere in the name still matches
# ("candidate_date"). "update" is NOT listed: an update column usually holds a date.
_QI_DATE_NON_DATE_WORDS = re.compile(
    r"candidate|validate|mandate|accommodate|consolidate|sedate", re.IGNORECASE
)
_QI_AGE_RE = re.compile(r"(^|_)age($|_|\d)|\bage\b", re.IGNORECASE)


def is_quasi_identifier_column(col: str) -> bool:
    """Return True for date/age columns that are unsafe to crosstab.

    A date or age value paired with any second variable can isolate individual
    participants; such columns are excluded from joint-distribution crosstabs.
    """
    canon = (col or "").strip().lower()
    if not canon:
        return False
    date_canon = _QI_DATE_NON_DATE_WORDS.sub(" ", canon)
    return bool(_QI_DATE_RE.search(date_canon) or _QI_AGE_RE.search(canon))


def is_join_unsafe_column(*names: str) -> bool:
    """Return True if any provided name is an identifier or quasi-identifier.
    """
    for name in names:
        if not name:
            continue
        if is_system_column(name) or is_quasi_identifier_column(name):
            return True
    return False


def apply_quasi_identifier_suppression(summary: dict[str, Any], col: str) -> dict[str, Any]:
    """Drop the value-level distribution for quasi-identifier columns.

    The aggregate counts (n_total/n_valid/n_missing/n_distinct) are kept, 
    but the per-value distribution is emptied. Continuous summaries (min/max/
    mean only) are left unchanged. Returns a shallow copy when it modifies.
    """
    if summary.get("type") == "categorical" and summary.get("distribution") and is_quasi_identifier_column(col):
        summary = dict(summary)
        summary["distribution"] = {}
        summary["distribution_suppressed"] = "quasi_identifier"
        # The extremes are single values of the suppressed distribution.
        summary.pop("numeric_min", None)
        summary.pop("numeric_max", None)
        if isinstance(summary.get("after_spec"), dict):
            summary["after_spec"] = {
                k: v for k, v in summary["after_spec"].items() if k not in ("min", "max")
            }
    if summary.get("value_counts") and is_quasi_identifier_column(col):
        summary = dict(summary)
        summary.pop("value_counts")
        summary["distribution_suppressed"] = "quasi_identifier"
    return summary


# ---------------------------------------------------------------------------
# Type inference
# ---------------------------------------------------------------------------

_CATEGORICAL_DTYPE_KINDS = {"O", "b", "U", "S"}  # object, bool, unicode, bytes


def infer_variable_type(
    series: pd.Series,
    n_distinct_threshold: int = 20,
) -> str:
    """Infer whether a variable is 'categorical' or 'continuous'.

    Rules (in priority order):
      1. String / object dtype → categorical
      2. Boolean dtype → categorical
      3. n_distinct <= threshold and every value a whole number → categorical
      4. Otherwise → continuous
    """
    if series.dtype.kind in _CATEGORICAL_DTYPE_KINDS:
        return "categorical"

    non_null = series.dropna()
    if len(non_null) == 0:
        return "continuous"  # can't tell; treat as numeric

    n_distinct = int(series.nunique(dropna=True))
    # Few distinct values mark a coded answer only when they are whole numbers:
    # an ECG interval recorded in hundredths of a second (0.08, 0.10, ...) has
    # few values but is a measurement, and typing it categorical drops it from
    # pooled means (T9).
    if n_distinct <= n_distinct_threshold and (non_null % 1 == 0).all():
        return "categorical"

    return "continuous"



# ---------------------------------------------------------------------------
# Source directory discovery
# ---------------------------------------------------------------------------

_CONSENT_GROUP_RE = re.compile(r"[-_]c\d+$", re.IGNORECASE)
_PHT_RE = re.compile(r"\bpht(\d{6,7})\b", re.IGNORECASE)


def _extract_pht_id(filename: str) -> str:
    """Extract PHT accession string from a filename (e.g. 'pht002239').

    Matches the ``phtNNNNNN`` pattern anywhere in the filename.  Falls back
    to ``"unknown"`` when no PHT accession can be found.
    """
    m = _PHT_RE.search(filename)
    return f"pht{m.group(1)}" if m else "unknown"


def discover_source_dirs(root: Path, cohort: str) -> list[Path]:
    """Walk *root* and return consent-group directories for this cohort.

    Expected BDC enclave layout (either naming convention)::

        <source_root>/
            <cohort_lower>_phs<accession>_c1/          <- short form
            <cohort_lower>_phs<accession>_c2/
            nih-nhlbi-topmed-parent-<cohort>-phs...-c1/ <- full BDC form
            dataqc-runs/   <- skipped

    Matches subdirectories whose names contain the cohort name
    (case-insensitive) and end with ``_c<N>`` or ``-c<N>``.
    """
    cohort_lower = cohort.lower()
    dirs: list[Path] = []
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        name = d.name.lower()
        if name == "dataqc-runs":
            continue
        # Match both short form (aric_phs..._c1) and full BDC enclave form
        # (nih-nhlbi-topmed-parent-aric-phs...-v8-r1-c1).
        if cohort_lower in name and _CONSENT_GROUP_RE.search(d.name):
            dirs.append(d)
    return dirs


def _leading_comment_lines(path: Path) -> int:
    """Number of lines before the header: leading lines that start with "#" or are blank."""
    opener = gzip.open if path.suffix == ".gz" else open
    count = 0
    with opener(path, "rt", encoding="latin-1") as fh:
        for line in fh:
            if line.startswith("#") or not line.strip():
                count += 1
                continue
            break
    return count


def load_source_data(
    source_dirs: list[Path],
    pht_filter: str | None = None,
    participant_col: str | None = None,
) -> Iterator[tuple[str, pd.DataFrame]]:
    """Yield raw phenotype TSV data grouped by PHT accession, one PHT at a time.

    Files from multiple consent-group directories for the *same* PHT are
    concatenated together.  MULTI files (whose names contain ``"MULTI"``) are
    deduplicated on the participant-ID column to avoid counting the same
    subject once per consent group.

    **Memory design**: uses a two-pass approach to limit peak memory usage.
    Pass 1 discovers and groups file *paths* by PHT accession (no reading).
    Pass 2 loads, concatenates, and yields exactly one PHT's DataFrame at a
    time, then explicitly frees the source frames before moving to the next
    PHT.  For large cohorts (e.g. WHI with 100+ tables), this keeps peak
    memory proportional to the largest single PHT rather than the whole study.

    Yields ``(pht_id, DataFrame)`` — one entry per distinct PHT, sorted by
    PHT accession.  The caller's ``for pht_label, df in loaded`` loop works
    unchanged.
    """
    _GLOB_PATTERNS = ("*.txt", "*.tsv", "*.txt.gz", "*.tsv.gz")

    # ------------------------------------------------------------------
    # Pass 1: discover file paths grouped by PHT — no reading yet.
    # ------------------------------------------------------------------
    pht_file_lists: dict[str, list[Path]] = {}
    pht_consent_dirs: dict[str, list[str]] = {}  # for logging
    pht_is_multi: dict[str, bool] = {}

    for src_dir in source_dirs:
        dir_files: list[Path] = []
        for pattern in _GLOB_PATTERNS:
            dir_files.extend(sorted(src_dir.glob(pattern)))

        for f in sorted(set(dir_files)):
            if f.name.startswith(".") or "Sample" in f.name:
                continue
            if pht_filter and pht_filter not in f.name:
                continue

            pht_id = _extract_pht_id(f.name)
            pht_file_lists.setdefault(pht_id, []).append(f)
            pht_consent_dirs.setdefault(pht_id, []).append(src_dir.name)
            if "MULTI" in f.name.upper():
                pht_is_multi[pht_id] = True

    if not pht_file_lists:
        return

    log.info("  Discovered %d distinct PHT(s) across %d dir(s)", len(pht_file_lists), len(source_dirs))

    # ------------------------------------------------------------------
    # Pass 2: load one PHT at a time, yield, then free before next PHT.
    # ------------------------------------------------------------------
    yielded = 0
    for pht_id in sorted(pht_file_lists):
        frames: list[pd.DataFrame] = []
        for f in pht_file_lists[pht_id]:
            src_dir_name = f.parent.name
            is_multi = pht_is_multi.get(pht_id, False)
            try:
                # Skip only the leading "#" header block: comment="#" would also
                # cut a data line at a "#" inside a free-text field, turning every
                # later column of that row into NaN (T1).
                df = pd.read_csv(
                    f,
                    sep="\t",
                    skiprows=_leading_comment_lines(f),
                    na_values=["", "NA", ".", "NaN"],
                    low_memory=False,
                    encoding="latin-1",
                )
                df.columns = df.columns.astype(str).str.strip()
                df["_consent_group"] = src_dir_name
                log.info(
                    "  [%s] %s: %d rows (pht=%s%s)",
                    src_dir_name, f.name, len(df), pht_id,
                    ", MULTI" if is_multi else "",
                )
                frames.append(df)
            except Exception as exc:
                log.warning("  Could not load %s: %s", f, exc)

        if not frames:
            continue

        combined = pd.concat(frames, ignore_index=True)
        row_count_before = len(combined)

        # Free the per-file frames immediately — only the combined df is needed.
        del frames
        gc.collect()

        if pht_is_multi.get(pht_id):
            # MULTI files list the same subjects in multiple consent groups, so
            # the same data row can appear once per consent group. Deduplicate on
            # the DATA columns only (excluding injected provenance columns such as
            # _consent_group) to drop those cross-consent-group copies while
            # PRESERVING legitimately distinct rows -- e.g. long-format tables with
            # multiple visits/measurements per subject. Deduplicating on the
            # subject-ID column alone silently truncated repeated-measures tables.
            # Bare consent columns are provenance too: they can differ per group.
            data_cols = [
                c for c in combined.columns
                if not str(c).startswith("_") and str(c).strip().lower() not in _CONSENT_COLUMNS
            ]
            if data_cols:
                combined = combined.drop_duplicates(subset=data_cols, keep="first")
                log.info(
                    "  MULTI dedup %s: %d -> %d rows (on %d data column(s))",
                    pht_id, row_count_before, len(combined), len(data_cols),
                )
            else:
                log.warning("  MULTI file %s: no data columns found for dedup", pht_id)

        log.info("  PHT %s: %d rows from %d file(s)", pht_id, len(combined), len(pht_file_lists[pht_id]))
        yielded += 1
        yield (pht_id, combined)
        # combined is now held only by the caller's loop variable; it will be
        # released when the loop moves to the next iteration.

    log.info("  Processed %d distinct PHT(s)", yielded)


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

def _spec_number(value: Any) -> int | float:
    """*value* as dm-bip hands a number to an expression: an integer stays an int.

    ``str({x}) in ['0', '1']`` must see ``'1'``, not ``'1.0'``, as the code
    keys of the aggregate filter path do.
    """
    number = float(value)
    return int(number) if number.is_integer() else number


def summarize_after_spec(
    series: pd.Series, apply: Any, keep_unchanged: bool = False,
) -> dict[str, Any] | None:
    """Moments of a column after the spec's own filter, null guards and constant remaps (T11).

    *apply* maps one raw value to the value the spec emits, in source units,
    or None (see ``expr_eval.source_value_after_spec``). Returns None when the
    spec changes no value, so the plain summary already describes it, unless
    *keep_unchanged*: a column typed categorical has no plain moments, so its
    after-spec moments are the only ones it has. With *keep_unchanged*, returns
    None unless over half of the column's values are numbers or text the spec
    turns into numbers: a coded column is not a measurement.
    """
    numeric_all = pd.to_numeric(series, errors="coerce")
    numeric = numeric_all.dropna()
    if numeric.empty:
        return None
    mapping: dict[Any, Any] = {}
    for value in numeric.unique():
        try:
            mapping[value] = apply(_spec_number(value))
        except Exception:  # an evaluator failure means the rule does not describe this column
            return None
    emitted = numeric.map(mapping)
    changed = int((emitted.isna() | (emitted != numeric)).sum())
    # A text code the spec turns into a number (ARIC troponin 'U' -> 0.003, a
    # below-detection substitute) enters the harmonized moments, so it must
    # enter these too; text the spec drops is already outside the plain summary.
    text = series[numeric_all.isna() & series.notna()].astype(str).str.strip()
    text = text[text != ""]
    substituted: list[pd.Series] = []
    for code in text.unique():
        try:
            value = apply(code)
        except Exception:
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            n = int((text == code).sum())
            substituted.append(pd.Series([float(value)] * n))
            changed += n
    if keep_unchanged:
        n_numeric = len(numeric) + sum(len(part) for part in substituted)
        if n_numeric * 2 <= len(numeric) + len(text):
            return None
    elif not changed:
        return None
    kept = pd.to_numeric(emitted, errors="coerce").dropna()
    if substituted:
        kept = pd.concat([kept, *substituted], ignore_index=True)
    stats = continuous_stats(kept)
    result = {
        "n_valid": int(len(kept)),
        "rows_changed": changed,
        **{k: stats.get(k) for k in ("mean", "sd", "min", "max", "median")},
    }
    n_rows_kept = _rows_kept_by_filter(series, getattr(apply, "keeps_row", None))
    if n_rows_kept is not None:
        result["n_rows_kept"] = n_rows_kept
    return result


def _rows_kept_by_filter(series: pd.Series, keeps_row: Any) -> int | None:
    """Rows of *series* the block's ``filter_rows`` keeps; None without a filter.

    Each value is tested as ``summarize_after_spec`` passes it: a number as a
    float, other text stripped, a blank as None. None also when the filter
    cannot be evaluated on some value, so a partial count is never reported.
    """
    if keeps_row is None:
        return None
    raw = series.astype(object)
    blank = raw.isna() | (raw.astype(str).str.strip() == "")
    kept = 0
    try:
        if blank.any() and keeps_row(None):
            kept += int(blank.sum())
        for value, n in raw[~blank].astype(str).str.strip().value_counts().items():
            try:
                typed: Any = _spec_number(value)
            except ValueError:
                typed = value
            if keeps_row(typed):
                kept += int(n)
    except Exception:  # noqa: BLE001 -- an evaluator failure means no exact count
        return None
    return kept


def compute_variable_summary(
    series: pd.Series,
    forced_type: str | None = None,
    n_distinct_threshold: int = 20,
) -> dict[str, Any]:
    """Compute summary statistics, auto-inferring type unless *forced_type* given."""
    var_type = forced_type or infer_variable_type(series, n_distinct_threshold)
    if var_type == "categorical":
        summary = categorical_stats(series)
        if summary.get("distribution_truncated"):
            # A truncated distribution hides its extreme codes in __other__, so
            # the compare cannot bound the range from the codes; a column whose
            # values are mostly numbers carries the numeric extremes instead.
            text = series.dropna().astype(str).str.strip()
            text = text[text != ""]
            numeric = pd.to_numeric(text, errors="coerce").dropna()
            if len(numeric) * 2 > len(text):
                summary["numeric_min"] = round(float(numeric.min()), 4)
                summary["numeric_max"] = round(float(numeric.max()), 4)
        return summary
    summary = continuous_stats(series)
    # A numerically typed variable with few distinct values is usually a coded
    # answer (0/1/9).  Keep its per-value counts so the compare can tell which
    # values a spec's filter_rows removes.
    by_value = categorical_stats(series)
    if 0 < by_value["n_distinct"] <= n_distinct_threshold:
        summary["value_counts"] = {code: info["n"] for code, info in by_value["distribution"].items()}
    return summary


# ---------------------------------------------------------------------------
# PHV name map (optional enhancement via dbGaP cache)
# ---------------------------------------------------------------------------

def load_phv_name_map(cache_dir: Path) -> dict[str, str]:
    """Load a PHV-accession → human-readable-name map from local dbGaP cache.

    Reads all ``*.data_dict.xml`` files under *cache_dir*/pheno_variable_summaries/.
    Returns empty dict if the path doesn't exist (graceful degradation).
    """
    return _shared_load_phv_name_map(
        cache_dir,
        info=lambda msg: log.info(msg),
        warning=lambda msg: log.warning(msg),
    )


def load_source_type_map(cache_dir: Path) -> dict[str, str]:
    """Load source column/PHV -> dbGaP-derived continuous/categorical type.

    The source TSVs commonly use variable names as headers, while YAML and
    dbGaP metadata use PHV accessions.  Store both keys so extraction can force
    the correct aggregate shape before row-level values are reduced to JSON.
    """
    type_map: dict[str, str] = {}
    pheno_dir = cache_dir / "pheno_variable_summaries"
    if not pheno_dir.exists():
        log.info("cache pheno_variable_summaries/ not found at %s -- source types unavailable", pheno_dir)
        return type_map

    files = list(pheno_dir.glob("*.data_dict.xml"))
    log.info("Loading dbGaP source types from %d data_dict.xml files...", len(files))
    for dd_file in files:
        try:
            tree = ET.parse(dd_file)
            for var in tree.getroot().findall(".//variable"):
                inferred_type = dbgap_variable_type(var)
                if not inferred_type:
                    continue
                phv_id = _canonical_phv_id(var.get("id", ""))
                name = (var.findtext("name") or "").strip().lower()
                if phv_id:
                    type_map[phv_id] = inferred_type
                if name:
                    type_map[name] = inferred_type
        except ET.ParseError as exc:
            log.warning("Could not parse PHV type XML %s: %s", dd_file.name, exc)

    log.info(
        "dbGaP source type map: %d keys (%d continuous, %d categorical)",
        len(type_map),
        sum(1 for v in type_map.values() if v == "continuous"),
        sum(1 for v in type_map.values() if v == "categorical"),
    )
    return type_map


# ---------------------------------------------------------------------------
# Visit-stratified row counts
# ---------------------------------------------------------------------------

def count_rows_per_visit(df: pd.DataFrame, visit_col: str | None) -> dict[str, int]:
    """Return {visit_label: row_count} dict if *visit_col* exists; else {}."""
    if not visit_col or visit_col not in df.columns:
        return {}
    counts = df[visit_col].value_counts(dropna=False).sort_index()
    return {str(k): int(v) for k, v in counts.items()}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Summarize raw dbGaP phenotype TSVs for one cohort. "
                    "Produces an aggregate-only JSON artifact for later comparison.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # --- required ---
    p.add_argument("--cohort", required=True, metavar="NAME",
                   help="Cohort name (e.g. SPIROMICS). Used in output file naming.")

    # --- source location: one of two forms ---
    src_group = p.add_mutually_exclusive_group(required=False)
    src_group.add_argument(
        "--source-root", metavar="DIR", default=None,
        help="Root directory containing consent-group subdirectories "
             "(named <cohort>_..._c<N>). Defaults to ./<COHORT> if omitted.")
    src_group.add_argument(
        "--source-dirs", metavar="DIR", nargs="+",
        help="Explicit list of consent-group directories to load (skip auto-discover).")

    # --- optional tuning ---
    p.add_argument("--visit-col", metavar="COL", default=None,
                   help="Column name holding visit label for stratified counts.")
    p.add_argument("--participant-col", metavar="COL", default=None,
                   help="Column holding participant ID for N-unique counting.")
    p.add_argument("--pht-filter", metavar="PHT", default=None,
                   help="Only load files whose names contain this PHT accession string "
                        "(e.g. pht002239). Substring match on filename.")
    p.add_argument("--phv-list", metavar="PHV", nargs="+",
                   help="If set, only summarize these specific columns (PHV accession IDs or column names).")
    p.add_argument("--n-distinct-threshold", type=int, default=None, metavar="N",
                   help="Max n_distinct to treat numeric variable as categorical "
                        "(default: source_extract.infer_type_distinct_threshold in thresholds.yaml, else 20).")
    p.add_argument("--thresholds", metavar="YAML",
                   help="Optional thresholds/config YAML. Defaults to compare/config/thresholds.yaml.")
    p.add_argument("--cache-dir", metavar="DIR",
                   help="Optional: path to dbGaP cache dir for a cohort, used to resolve PHV→name.")
    p.add_argument("--yaml-dir", metavar="DIR",
                   help="Optional: path to HV transform YAML directory. "
                        "When supplied, pre-scans YAML files for multi-PHV case() conditions "
                        "and computes pairwise crosstabs during extraction. "
                        "Adds 'joint_distributions_by_pht' to the output JSON, enabling "
                        "exact (non-SKIP) comparisons for multi-PHV conditions in compare.")
    p.add_argument("--scope-to-yaml", action="store_true",
                   help="Summarize only the columns for PHVs referenced by --yaml-dir "
                        "(ignored with --phv-list). Far fewer columns and much less memory "
                        "(FHS: ~90k columns -> a few hundred), but the extract then covers "
                        "only the specs as they stood when it ran. Default: every column.")
    p.add_argument("--no-joint-distributions", action="store_true",
                   help="Skip the multi-PHV case() joint-distribution crosstabs even when "
                        "--yaml-dir is given. The crosstabs power QAQC's exact multi-PHV "
                        "comparisons but can be tens of thousands of pairs (FHS: ~33k), which "
                        "dominates output size and memory. Table S4 does not need them — it "
                        "reads only variables_by_pht.")

    # --- output ---
    p.add_argument("--output-dir", metavar="DIR", default=None,
                   help="Directory to write output files. "
                        "Defaults to <source-root>/dataqc-runs/ (or ./<COHORT>/dataqc-runs/ "
                        "when source-root is defaulted from cohort name).")
    p.add_argument("--output", metavar="FILE",
                   help="Override JSON output filename.")
    p.add_argument("--verbose", action="store_true")

    args = p.parse_args(argv)
    if args.scope_to_yaml and not args.yaml_dir:
        p.error("--scope-to-yaml requires --yaml-dir")
    return args


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)

    if args.verbose:
        log.setLevel(logging.DEBUG)
        _console_handler.setLevel(logging.DEBUG)  # restore full console output

    config = load_source_extract_config(Path(args.thresholds) if args.thresholds else None)
    source_cfg = config.get("source_extract", {}) if isinstance(config, dict) else {}
    n_distinct_threshold = (
        args.n_distinct_threshold
        if args.n_distinct_threshold is not None
        else int(source_cfg.get("infer_type_distinct_threshold", 20))
    )

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    cohort_lower = args.cohort.lower()

    try:
        log.info("=== HV-DataQC Source Extractor ===")
        log.info("Cohort:    %s", args.cohort)
        log.info("Timestamp: %s", timestamp)
        log.info("Infer-type distinct threshold: %d", n_distinct_threshold)

        # ------------------------------------------------------------------
        # 1. Resolve source directories
        # ------------------------------------------------------------------
        if args.source_dirs:
            source_dirs = [Path(d) for d in args.source_dirs]
            resolved_root = source_dirs[0].parent  # for output-dir default
            log.info("Using %d explicit source directories", len(source_dirs))
        else:
            # Default source-root to ./<COHORT> when not specified
            root = Path(args.source_root) if args.source_root else Path(args.cohort)
            if not root.is_dir():
                log.error(
                    "Source root does not exist: %s  "
                    "(pass --source-root DIR or --source-dirs DIR [DIR ...])",
                    root,
                )
                sys.exit(1)
            source_dirs = discover_source_dirs(root, args.cohort)
            resolved_root = root
            log.info("Discovered %d consent-group directories under %s", len(source_dirs), root)

        if not source_dirs:
            log.error("No consent-group directories found — exiting.")
            sys.exit(1)

        # ------------------------------------------------------------------
        # 1b. Resolve output directory
        # ------------------------------------------------------------------
        output_dir = Path(args.output_dir) if args.output_dir else (resolved_root / "dataqc-runs")
        output_dir.mkdir(parents=True, exist_ok=True)

        # Create a timestamped run subdirectory and a latest_source symlink
        run_dir = output_dir / f"source_{timestamp}"
        run_dir.mkdir(exist_ok=True)
        latest_link = output_dir / "latest_source"
        if latest_link.is_dir() and not latest_link.is_symlink():
            # Legacy: earlier runs created a real directory here; replace with symlink.
            import shutil
            shutil.rmtree(latest_link)
        else:
            latest_link.unlink(missing_ok=True)
        latest_link.symlink_to(run_dir.name)
        log.info("Output dir: %s", run_dir)
        log.info("Symlink:    %s -> %s", latest_link, run_dir.name)

        log_path = run_dir / f"{cohort_lower}_source_extract_{timestamp}.log"
        # File logging only — no stdout redirection. The matching
        # `_close_file_logging()` call lives in the outer `finally` block.
        _add_file_logging(log_path)

        # ------------------------------------------------------------------
        # 2. Load all TSVs — lazy generator, one PHT at a time.
        # ------------------------------------------------------------------
        _source_gen = load_source_data(source_dirs, args.pht_filter, args.participant_col)
        _first = next(_source_gen, None)
        if _first is None:
            log.error("No data loaded — check --source-root / --source-dirs.")
            sys.exit(1)
        loaded = itertools.chain([_first], _source_gen)

        # ------------------------------------------------------------------
        # 3. Optional PHV name map
        # ------------------------------------------------------------------
        phv_name_map: dict[str, str] = {}
        phv_to_pht: dict[str, str] = {}
        source_type_map: dict[str, str] = {}
        if args.cache_dir:
            cache_path = Path(args.cache_dir)
            if cache_path.is_dir():
                phv_name_map = load_phv_name_map(cache_path)
                phv_to_pht = load_phv_to_pht_map(cache_path)
            source_type_map = load_source_type_map(cache_path)

        # ------------------------------------------------------------------
        # 3b. Optional: pre-scan YAML for multi-PHV pairs (for --yaml-dir)
        # ------------------------------------------------------------------
        phv_pairs: list[tuple[str, str]] = []
        yaml_phvs: set[str] = set()
        data_yaml_phvs: set[str] = set()
        after_spec_rules: dict[tuple[str, str], Any] = {}
        if args.yaml_dir:
            yaml_dir_path = Path(args.yaml_dir)
            if yaml_dir_path.is_dir():
                yaml_phvs = scan_yaml_for_phvs(yaml_dir_path)
                data_yaml_phvs = scan_yaml_for_data_phvs(yaml_dir_path)
                for phv, (rule_expr, rule_filter, rule_missing) in scan_yaml_for_value_rules(yaml_dir_path).items():
                    apply = source_value_after_spec(rule_expr, rule_filter, phv, rule_missing)
                    name = phv_name_map.get(phv, "").lower()
                    if apply and name and phv in phv_to_pht:
                        after_spec_rules[(phv_to_pht[phv], name)] = apply
                # Crosstabs are skippable: S4 only needs variables_by_pht, and
                # the pair set can be huge (FHS ~33k pairs), dominating memory.
                phv_pairs = (
                    [] if args.no_joint_distributions
                    else scan_yaml_for_phv_pairs(yaml_dir_path)
                )
                log.info(
                    "YAML pre-scan (%s): found %d PHV(s), %d multi-PHV pair(s) to crosstab%s",
                    yaml_dir_path, len(yaml_phvs), len(phv_pairs),
                    " (joint distributions disabled)" if args.no_joint_distributions else "",
                )
                if log.isEnabledFor(logging.DEBUG):
                    for pa, pb in phv_pairs:
                        log.debug("  Pair: %s + %s", pa, pb)
            else:
                log.warning("--yaml-dir does not exist: %s — skipping joint distribution pre-scan", yaml_dir_path)

        # An empty PHV name map (--cache-dir missing or cache empty) leaves
        # crosstab pairs and --scope-to-yaml columns unresolvable: the extract
        # comes out nearly empty, and a scoped one still records every spec PHV
        # in scoped_to_phvs, so the S4 staleness check would reuse it as
        # current.  Fail before any extract is written.
        if (phv_pairs or args.scope_to_yaml) and not phv_name_map:
            need = "multi-PHV pairs to crosstab" if phv_pairs else "--scope-to-yaml columns"
            raise SystemExit(
                f"ERROR: --yaml-dir needs PHV names for {need} but "
                "--cache-dir was not provided or resolved no PHV names.\n"
                "Provide --cache-dir pointing to the cohort's dbGaP cache so "
                "PHV accessions can be resolved to TSV column names."
            )

        # ------------------------------------------------------------------
        # 4. Optional column filter
        # ------------------------------------------------------------------
        phv_filter_set: set[str] = set()
        # Spec PHVs this extract was scoped to; None means no spec scoping.
        # run_s4_report.sh compares it to the current specs to spot stale extracts.
        scoped_to_phvs: list[str] | None = None
        if args.phv_list:
            phv_filter_set = {c.strip().lower() for c in args.phv_list}
            log.info("Column filter active (explicit --phv-list): %d columns", len(phv_filter_set))
        elif args.scope_to_yaml:
            if not yaml_phvs:
                raise SystemExit(
                    "ERROR: --scope-to-yaml needs --yaml-dir to name a directory "
                    "whose specs reference at least one PHV."
                )
            phv_filter_set = scope_columns_to_yaml_phvs(yaml_phvs, phv_name_map)
            scoped_to_phvs = sorted(yaml_phvs)
            log.info(
                "Column filter active (--scope-to-yaml): %d spec PHV(s) -> %d column name(s).",
                len(yaml_phvs), len(phv_filter_set),
            )

        # ------------------------------------------------------------------
        # 5. Summarize variables across all pht frames
        # ------------------------------------------------------------------
        variables_by_pht: dict[str, dict] = {}   # {pht: {col_key: summary}}
        joint_distributions_by_pht: dict[str, dict] = {}   # {pht: {pair_key: crosstab}}
        total_rows_all = 0
        total_rows_by_pht: dict[str, int] = {}
        total_participants: int | None = None
        participant_ids: set[str] = set()
        participants_by_pht: dict[str, int] = {}   # unique participant count per PHT
        mapped_source_participant_ids: set[str] = set()
        mapped_data_participant_ids: set[str] = set()
        mapped_source_phts: set[str] = set()
        mapped_participants_by_pht: dict[str, int] = {}
        rows_per_visit_combined: dict[str, int] = {}

        _pht_seen = 0
        _PROGRESS_EVERY = 50
        for pht_label, df in loaded:
            log.info("--- Processing %s (%d rows) ---", pht_label, len(df))
            total_rows_all += len(df)
            total_rows_by_pht[pht_label] = len(df)
            # Progress tick at WARNING level so it shows even when the console
            # is quiet (default). Periodic so it does not itself become noise.
            _pht_seen += 1
            if _pht_seen % _PROGRESS_EVERY == 0:
                log.warning("  ... processed %d PHTs", _pht_seen)

            # Visit stratification
            visit_col = args.visit_col
            if visit_col is None:
                # Auto-detect common visit column names across cohorts:
                # - VISIT / EXAM / VISIT_LABEL — generic / SPIROMICS / CHS
                # - phase_study — COPDGene (P1, P2, P3)
                # - visitnum — COPDGene numeric visit number
                # - phase — generic phase column
                for candidate in (
                    "VISIT", "visit", "EXAM", "exam", "VISIT_LABEL",
                    "phase_study", "visitnum", "phase",
                ):
                    if candidate in df.columns:
                        visit_col = candidate
                        log.info("  Auto-detected visit column: %s", visit_col)
                        break

            rpv = count_rows_per_visit(df, visit_col)
            for k, v in rpv.items():
                rows_per_visit_combined[k] = rows_per_visit_combined.get(k, 0) + v

            # Participant N — use explicit --participant-col if given, otherwise
            # fall back to standard dbGaP system ID columns (case-insensitive).
            # These columns are filtered from variable stats but are valid for
            # counting unique participants.
            part_col = args.participant_col
            if part_col is None:
                cols_lower = {c.lower(): c for c in df.columns}
                for candidate in ("dbgap_subject_id", "topmed_subject_id", "subject_id"):
                    if candidate in cols_lower:
                        part_col = cols_lower[candidate]
                        log.info("  Auto-detected participant column: %s", part_col)
                        break
            if part_col and part_col in df.columns:
                n_unique_here = int(df[part_col].nunique(dropna=True))
                pht_participant_ids = {
                    _canonical_participant_id(v) for v in df[part_col].dropna().unique()
                }
                participant_ids.update(pht_participant_ids)
                participants_by_pht[pht_label] = n_unique_here
                log.info("  Unique participants in %s: %d", pht_label, n_unique_here)
                if total_participants is None:
                    total_participants = n_unique_here
                else:
                    total_participants = max(total_participants, n_unique_here)

                if yaml_phvs:
                    cols_lower = {c.lower() for c in df.columns}
                    # Match on the PHV's own table when the cache says which it
                    # is: a bare column name such as SUBJID or SUBJECT_ID is in
                    # every table, so name matching alone marks the subject
                    # table (with its consent-0 rows) as mapped (T12).
                    table_phvs = {
                        phv for phv in yaml_phvs
                        if (phv_to_pht.get(phv, pht_label) == pht_label)
                        and (phv in cols_lower or phv_name_map.get(phv, "").lower() in cols_lower)
                    }
                    if table_phvs & data_yaml_phvs:
                        mapped_data_participant_ids.update(pht_participant_ids)
                    if table_phvs:
                        mapped_source_phts.add(pht_label)
                        mapped_participants_by_pht[pht_label] = n_unique_here
                        mapped_source_participant_ids.update(pht_participant_ids)
                        log.info(
                            "  YAML-mapped participant universe includes %s: %d PHV(s), %d participants",
                            pht_label, len(table_phvs), n_unique_here,
                        )

            # Iterate columns
            for col in df.columns:
                if is_system_column(col):
                    log.debug("  Skipping system column: %s", col)
                    continue

                col_key = col.strip().lower()

                # Apply optional filter
                if phv_filter_set and col_key not in phv_filter_set:
                    log.debug("  Filtered out: %s", col)
                    continue

                forced_type = source_type_map.get(col_key)
                summary = compute_variable_summary(
                    df[col],
                    forced_type=forced_type,
                    n_distinct_threshold=n_distinct_threshold,
                )
                if forced_type:
                    summary["_type_source"] = "dbGaP_data_dictionary"
                rule = after_spec_rules.get((pht_label, col_key))
                if rule and summary.get("type") in ("continuous", "categorical"):
                    adjusted = summarize_after_spec(
                        df[col], rule, keep_unchanged=summary.get("type") == "categorical",
                    )
                    if adjusted:
                        summary["after_spec"] = adjusted
                # Suppress value enumeration for date/age quasi-identifier
                # columns (kept for aggregate stats, not per-value distribution).
                summary = apply_quasi_identifier_suppression(summary, col)
                summary["_col_original"] = col
                summary["_pht"] = pht_label
                if col in phv_name_map:
                    summary["name"] = phv_name_map[col]
                elif col.lower() in phv_name_map:
                    summary["name"] = phv_name_map[col.lower()]

                variables_by_pht.setdefault(pht_label, {})[col_key] = summary
                log.debug("  Summarized: %s (%s, n_valid=%d)", col, summary["type"], summary.get("n_valid", 0))

            log.info("  PHT %s: %d variables", pht_label, len(variables_by_pht.get(pht_label, {})))

            # Joint distributions — only when --yaml-dir was supplied and
            # the pre-scan found at least one pair to compute.
            if phv_pairs:
                pht_joints = _compute_joint_distributions(df, phv_pairs, phv_name_map)
                if pht_joints:
                    joint_distributions_by_pht[pht_label] = pht_joints
                    log.info(
                        "  PHT %s: %d joint distribution(s) computed",
                        pht_label, len(pht_joints),
                    )

        if participant_ids:
            total_participants = len(participant_ids)
            log.info("Unique participants (cross-PHT union): %d", total_participants)
            if participants_by_pht:
                max_pht = max(participants_by_pht, key=participants_by_pht.get)
                log.info("  Largest single-PHT count: %s (%d)", max_pht, participants_by_pht[max_pht])

        participant_denominators: dict[str, Any] = {}
        if total_participants is not None:
            participant_denominators["all_source_union_n"] = total_participants
        if participants_by_pht:
            max_pht = max(participants_by_pht, key=participants_by_pht.get)
            participant_denominators.update({
                "max_source_pht": max_pht,
                "max_source_pht_n": participants_by_pht[max_pht],
            })
        if mapped_source_phts:
            mapped_max_pht = max(mapped_participants_by_pht, key=mapped_participants_by_pht.get)
            participant_denominators.update({
                "mapped_source_phts": sorted(mapped_source_phts),
                "mapped_source_union_n": len(mapped_source_participant_ids),
                "mapped_data_union_n": len(mapped_data_participant_ids),
                "mapped_source_max_pht": mapped_max_pht,
                "mapped_source_max_pht_n": mapped_participants_by_pht[mapped_max_pht],
            })
            log.info(
                "Unique participants (YAML-mapped PHT union): %d across %d PHT(s)",
                len(mapped_source_participant_ids), len(mapped_source_phts),
            )

        # ------------------------------------------------------------------
        # 6. Build output document
        # ------------------------------------------------------------------
        output_doc: dict[str, Any] = {
            "metadata": {
                "source": "raw_dbgap",
                "cohort": args.cohort,
                "extracted_at": timestamp,
                "n_source_dirs": len(source_dirs),
                "source_dirs": [str(d) for d in source_dirs],
                "phts_loaded": [pht for pht, _ in loaded],
                "n_distinct_threshold": n_distinct_threshold,
                "phv_list": args.phv_list,
                "scoped_to_phvs": scoped_to_phvs,
            },
            "total_rows": total_rows_all,
            "total_rows_by_pht": total_rows_by_pht,
            "rows_per_visit": rows_per_visit_combined,
            "participants_by_pht": participants_by_pht,
            "participant_denominators": participant_denominators,
            "variables_by_pht": variables_by_pht,
        }
        if total_participants is not None:
            output_doc["total_participants"] = total_participants
        if joint_distributions_by_pht:
            output_doc["joint_distributions_by_pht"] = joint_distributions_by_pht
            n_total_pairs = sum(len(v) for v in joint_distributions_by_pht.values())
            log.info(
                "Joint distributions: %d pair(s) across %d PHT(s)",
                n_total_pairs, len(joint_distributions_by_pht),
            )

        # ------------------------------------------------------------------
        # 7. Write JSON
        # ------------------------------------------------------------------
        if args.output:
            out_path = run_dir / args.output
        else:
            out_path = run_dir / f"{cohort_lower}_source_{timestamp}.json"

        total_var_entries = sum(len(v) for v in variables_by_pht.values())
        log.info("Writing %d variable summaries to %s", total_var_entries, out_path)
        _write_json_atomic(out_path, output_doc)

        # Completion summary at WARNING level so it shows on the quiet default
        # console (full per-PHT detail is in the run log file).
        log.warning("Done: %d variable summaries, %d rows -> %s",
                    total_var_entries, total_rows_all, out_path)

    finally:
        _close_file_logging()


if __name__ == "__main__":
    main()
