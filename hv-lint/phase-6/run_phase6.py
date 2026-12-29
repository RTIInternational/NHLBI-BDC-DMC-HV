#!/usr/bin/env python3
"""HV-Lint Phase 6 Manager: Run study-guide conformance.

Orchestrates the Phase 6 sub-components:
  1. Study-guide conformance (validate_guide_conformance.py) -- checks 6.0-6.6
  2. Study-profile files (validate_study_profile.py) -- check 6.8

Usage:
    python hv-lint/phase-6/run_phase6.py
    python hv-lint/phase-6/run_phase6.py --cohort FHS
    python hv-lint/phase-6/run_phase6.py --guides-dir path/to/study_guide_VT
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

COMPONENTS = {
    "guide-conformance": {
        "script": SCRIPT_DIR / "validate_guide_conformance.py",
        "label": "Study-Guide Conformance (6.0-6.6)",
        "cohort_flag": "--cohort",
        "extra_args": [],
    },
    "study-profile": {
        "script": SCRIPT_DIR / "validate_study_profile.py",
        "label": "Study-Profile Files (6.8)",
        "cohort_flag": "--cohort",
        "extra_args": [],
    },
}


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="HV-Lint Phase 6 Manager: run study-guide conformance"
    )
    p.add_argument(
        "--cohort", default="all",
        help="Cohort to validate (e.g., ARIC) or 'all' (default: all)",
    )
    p.add_argument(
        "--skip", nargs="*", default=[],
        choices=list(COMPONENTS.keys()),
        help="Skip one or more components",
    )
    p.add_argument(
        "--fail-on", default="error",
        choices=["critical", "error", "high", "warning", "info"],
        help="Minimum severity to cause non-zero exit (default: error)",
    )
    p.add_argument(
        "--hv-root",
        help="Path to an HV repo clone (overrides auto-detection)",
    )
    p.add_argument(
        "--guides-dir", default=None,
        help="Study-guide directory (default: <HV root>/study_guide_VT)",
    )
    return p.parse_args()


def run_component(name: str, cohort: str, fail_on: str, guides_dir: str | None) -> int:
    """Run a single Phase 6 component and return its exit code."""
    comp = COMPONENTS[name]
    script = comp["script"]
    if not script.exists():
        # A component that is not on disk did not run, so it cannot have passed.
        print(f"  ERROR: {script.name} not found -- this component DID NOT RUN",
              file=sys.stderr)
        return 1

    cmd = [sys.executable, str(script)]
    if comp["cohort_flag"] and cohort.lower() != "all":
        cmd.extend([comp["cohort_flag"], cohort])
    cmd.extend(["--fail-on", fail_on])
    if guides_dir:
        cmd.extend(["--guides-dir", guides_dir])
    cmd.extend(comp["extra_args"])

    return subprocess.run(cmd).returncode


def main() -> int:
    args = parse_args()
    args.cohort = args.cohort.strip()
    skip_set = set(args.skip)

    # Propagate --hv-root to child processes via environment variable
    if args.hv_root:
        os.environ["HV_ROOT"] = str(Path(args.hv_root).resolve())

    # Canonicalise the cohort to the casing its study folder uses, BEFORE any component
    # runs -- see run_all.py for the COPDGene casing defect this guards against.
    if args.cohort.lower() != "all":
        args.cohort = _cohorts.canonical_cohort(args.cohort)
    guides_dir = str(Path(args.guides_dir).resolve()) if args.guides_dir else None

    print("=" * 70)
    print("HV-Lint Phase 6: Study-Guide Conformance")
    print(f"Cohort: {args.cohort}")
    if args.hv_root:
        print(f"HV root: {os.environ['HV_ROOT']}")
    if guides_dir:
        print(f"Guides dir: {guides_dir}")
    print("=" * 70)

    results: dict[str, int] = {}
    for name, comp in COMPONENTS.items():
        if name in skip_set:
            print(f"\n--- {comp['label']} [SKIPPED] ---\n")
            continue
        print(f"\n--- {comp['label']} ---\n")
        results[name] = run_component(name, args.cohort, args.fail_on, guides_dir)

    print(f"\n{'=' * 70}")
    print("Phase 6 Summary")
    print(f"{'=' * 70}")
    for name, rc in results.items():
        status = "PASSED" if rc == 0 else "FAILED"
        print(f"  {COMPONENTS[name]['label']:<50s} {status}")

    if any(rc != 0 for rc in results.values()):
        print("\nPhase 6 FAILED -- one or more components reported errors")
        return 1
    print("\nPhase 6 PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
