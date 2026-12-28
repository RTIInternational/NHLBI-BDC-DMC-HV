#!/usr/bin/env python3
"""HV-Lint Phase 1 Manager: Run all YAML structural & formatting checks.

Orchestrates the six Phase 1 sub-components in sequence:
  1. yamllint                (run_yamllint.py)
  2. Quoting rules           (check_quoting_rules.py)
  3. Structural checks       (validate_yaml_structure.py)            -- checks 1.1-1.5, 1.7, 1.9-1.11, 1.13, 1.15
  4. Cross-block consistency (check_cross_block_consistency.py)      -- check 1.6
  5. Cross-file PHT labels   (check_cross_file_pht_consistency.py)   -- checks 1.8, 1.14
  6. Cross-file duplicates   (check_cross_file_duplicates.py)        -- check 1.12

Each sub-component runs independently and reports its own findings.
The manager collects exit codes and reports a consolidated summary.

Before any component, the manager fails the phase when ``priority_variables_transform/`` holds
a directory with YAML in it that is not a study folder (``<COHORT>-ingest`` or ``phs######.v#``,
``_paths.study_token``): no phase scans one, so its specs would pass lint unread.

Usage:
    python hv-lint/phase-1/run_phase1.py                    # all cohorts
    python hv-lint/phase-1/run_phase1.py --cohort FHS       # single cohort
    python hv-lint/phase-1/run_phase1.py --skip yamllint    # skip a step
    python hv-lint/phase-1/run_phase1.py --cache-dir <dir>  # dbGaP indexes for 1.8 / 1.14
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent

sys.path.insert(0, str(SCRIPT_DIR.parent))
import _cohorts  # noqa: E402
import _paths  # noqa: E402

COMPONENTS = {
    "yamllint": {
        "script": SCRIPT_DIR / "run_yamllint.py",
        "label": "yamllint",
        "cohort_flag": "--cohort",
        # Never --summary here: CI reads this output, and the summary prints counts with no
        # file or line. Parsable keeps each finding on one `file:line:col` line.
        "extra_args": ["--format", "parsable"],
        "supports_fail_on": False,
        "supports_cache_dir": False,
    },
    "quoting": {
        "script": SCRIPT_DIR / "check_quoting_rules.py",
        "label": "Quoting Rules (Issue #387)",
        "cohort_flag": "--cohort",
        # Never --summary here (see yamllint above): the full mode prints each finding's
        # file and line, then the same summary.
        "extra_args": [],
        "supports_fail_on": False,
        "supports_cache_dir": False,
    },
    "structure": {
        "script": SCRIPT_DIR / "validate_yaml_structure.py",
        "label": "Structural Checks (1.1-1.5, 1.7, 1.9-1.11, 1.13, 1.15)",
        "cohort_flag": "--cohort",
        "extra_args": [],
        "supports_fail_on": True,
        "supports_cache_dir": False,
    },
    "cross-block": {
        "script": SCRIPT_DIR / "check_cross_block_consistency.py",
        "label": "Cross-Block Slot Consistency (1.6)",
        "cohort_flag": "--cohort",
        "extra_args": [],
        "supports_fail_on": True,
        "supports_cache_dir": False,
    },
    "cross-file-pht": {
        "script": SCRIPT_DIR / "check_cross_file_pht_consistency.py",
        "label": "Cross-File PHT Visit Label Consistency (1.8, 1.14)",
        "cohort_flag": "--cohort",
        "extra_args": [],
        "supports_fail_on": True,
        "supports_cache_dir": True,
    },
    "cross-file-dup": {
        "script": SCRIPT_DIR / "check_cross_file_duplicates.py",
        "label": "Cross-File Identical Blocks (1.12)",
        "cohort_flag": "--cohort",
        "extra_args": [],
        "supports_fail_on": True,
        "supports_cache_dir": False,
    },
}


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="HV-Lint Phase 1 Manager: run all YAML structural checks"
    )
    p.add_argument(
        "--cohort", default="all",
        help="Cohort to validate (e.g., ARIC) or 'all' (default: all)"
    )
    p.add_argument(
        "--skip", nargs="*", default=[],
        choices=list(COMPONENTS.keys()),
        help="Skip one or more components (e.g., --skip yamllint)"
    )
    p.add_argument(
        "--fail-on", default="error",
        choices=["critical", "error", "high", "warning", "info"],
        help="Passed to validate_yaml_structure.py (default: error)"
    )
    p.add_argument(
        "--cache-dir", default=None,
        help="dbGaP index directory for the components that read one (1.8 / 1.14); "
             "default: each component's own (hv-lint/dbgap-cache)"
    )
    p.add_argument(
        "--hv-root",
        help="Path to an HV repo clone (overrides auto-detection)"
    )
    return p.parse_args()


def run_component(name: str, cohort: str, fail_on: str, cache_dir: str | None = None) -> int:
    """Run a single Phase 1 component and return its exit code."""
    comp = COMPONENTS[name]
    script = comp["script"]
    if not script.exists():
        # A component that is not on disk did not run, so it cannot have passed. This
        # returned 0 -- a missing checker was silently indistinguishable from a clean one.
        print(f"  ERROR: {script.name} not found -- this component DID NOT RUN",
              file=sys.stderr)
        return 1

    cmd = [sys.executable, str(script)]

    if comp["cohort_flag"] and cohort.lower() != "all":
        cmd.extend([comp["cohort_flag"], cohort])

    cmd.extend(comp["extra_args"])

    if comp.get("supports_fail_on"):
        cmd.extend(["--fail-on", fail_on])

    # Only a component that reads the cache accepts the flag; any other would exit 2 on it.
    if cache_dir and comp.get("supports_cache_dir"):
        cmd.extend(["--cache-dir", cache_dir])

    result = subprocess.run(cmd)
    return result.returncode


def main() -> int:
    args = parse_args()
    skip_set = set(args.skip)

    # Propagate --hv-root to child processes via environment variable
    if args.hv_root:
        os.environ["HV_ROOT"] = str(Path(args.hv_root).resolve())

    # Canonicalise the cohort to the casing its study folder actually uses, BEFORE any
    # component runs -- see run_all.py for the COPDGene casing defect this guards against.
    # `all` in any case is forwarded as lowercase `all`: run_yamllint and check_quoting_rules
    # compare with exactly "all", and would otherwise look for an `ALL-ingest` directory.
    args.cohort = _cohorts.cohort_arg(args.cohort)

    print("=" * 70)
    print("HV-Lint Phase 1: YAML Structural & Formatting")
    print(f"Cohort: {args.cohort}")
    if args.hv_root:
        print(f"HV root: {os.environ['HV_ROOT']}")
    if args.cache_dir:
        print(f"Cache: {args.cache_dir}")
    print("=" * 70)

    results: dict[str, int] = {}

    # Whatever --cohort names: an unrecognised folder is in no cohort, so no selection reaches it.
    stray = _paths.unrecognised_study_dirs(_paths.find_transform_dir())
    if stray:
        print("\n--- Study folder names ---\n")
        for name in stray:
            print(f"  ERROR: priority_variables_transform/{name}/ holds YAML but is not a study "
                  f"folder (<COHORT>-ingest or phs######.v#), so NO PHASE CHECKS IT. Rename it.",
                  file=sys.stderr)
        results["folders"] = 1

    for name, comp in COMPONENTS.items():
        if name in skip_set:
            print(f"\n--- {comp['label']} [SKIPPED] ---\n")
            continue
        print(f"\n--- {comp['label']} ---\n")
        rc = run_component(name, args.cohort, args.fail_on, args.cache_dir)
        results[name] = rc

    # Consolidated summary
    print(f"\n{'=' * 70}")
    print("Phase 1 Summary")
    print(f"{'=' * 70}")
    for name, rc in results.items():
        label = COMPONENTS[name]["label"] if name in COMPONENTS else "Study folder names"
        status = "PASSED" if rc == 0 else "FAILED"
        print(f"  {label:<40s} {status}")

    any_failed = any(rc != 0 for rc in results.values())
    if any_failed:
        print(f"\nPhase 1 FAILED -- one or more components reported errors")
        return 1
    else:
        print(f"\nPhase 1 PASSED")
        return 0


if __name__ == "__main__":
    sys.exit(main())
