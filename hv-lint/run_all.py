#!/usr/bin/env python3
"""Run all HV-Lint phases against a cohort (or all cohorts).

Output is written to both the terminal and a timestamped Markdown report
in ``hv-lint/reports/`` (git-ignored).

Usage:
    python hv-lint/run_all.py --cohort WHI
    python hv-lint/run_all.py --cohort all
    python hv-lint/run_all.py --cohort ARIC --skip phase2
    python hv-lint/run_all.py --cohort FHS --fail-on warning
    python hv-lint/run_all.py --cohort WHI --no-report
    HVLINT_PRUNE=1 python hv-lint/run_all.py --cohort all            # drop fixed known issues
    HVLINT_UPDATE_BASELINE=1 python hv-lint/run_all.py --cohort all  # accept WARNING changes
    HVLINT_PRUNE=1 HVLINT_PRUNE_REMOVED=1 python hv-lint/run_all.py --cohort all
                                     # also drop entries whose file/block was removed (listed)
"""

from __future__ import annotations

import argparse
import atexit
import io
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPORTS_DIR = SCRIPT_DIR / "reports"

sys.path.insert(0, str(SCRIPT_DIR))
import _cohorts  # noqa: E402
import _known_issues  # noqa: E402

PHASES = {
    "phase1": {
        "script": SCRIPT_DIR / "phase-1" / "run_phase1.py",
        "label": "Phase 1 -- YAML Structure & Formatting",
        "needs_cache": True,
    },
    "phase2": {
        "script": SCRIPT_DIR / "phase-2" / "run_phase2.py",
        "label": "Phase 2 -- BDC-HM Model Conformance",
        "needs_cache": False,
    },
    "phase3": {
        "script": SCRIPT_DIR / "phase-3" / "run_phase3.py",
        "label": "Phase 3 -- dbGaP Cross-Reference",
        "needs_cache": True,
    },
    "phase5": {
        "script": SCRIPT_DIR / "phase-5" / "run_phase5.py",
        "label": "Phase 5 -- Visit Structure Validation",
        "needs_cache": True,
    },
    "phase6": {
        "script": SCRIPT_DIR / "phase-6" / "run_phase6.py",
        "label": "Phase 6 -- Study-Guide Conformance",
        "needs_cache": False,
    },
}


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Run all HV-Lint phases in sequence"
    )
    p.add_argument(
        "--expect-study", default=None,
        help="Fail unless the dbGaP cache was built from this study (phs000287 or "
             "phs000287.v7). Phase 3 only -- it is the phase that cross-references PHVs.",
    )
    p.add_argument(
        "--cohort", default="all",
        help="Cohort to validate (e.g., WHI) or 'all' (default: all)"
    )
    p.add_argument(
        "--skip", nargs="*", default=[],
        choices=list(PHASES.keys()),
        help="Skip one or more phases (e.g., --skip phase2)"
    )
    p.add_argument(
        "--fail-on", default="error",
        choices=["critical", "error", "high", "warning", "info"],
        help="Minimum severity for non-zero exit (default: error)"
    )
    p.add_argument(
        "--cache-dir", default=None,
        help="Index directory (default: hv-lint/dbgap-cache)"
    )
    p.add_argument(
        "--hv-root",
        help="Path to HV repo clone (overrides auto-detection)"
    )
    p.add_argument(
        "--bdchm-ref", default=None,
        help="Git ref for BDCHM schema in Phase 2 (default: the pinned BDCHM_REF in "
             "phase-2/validate_model_conformance.py)"
    )
    p.add_argument(
        "--bdchm-schema", default=None,
        help="Local BDCHM schema file for Phase 2 (overrides --bdchm-ref)"
    )
    p.add_argument(
        "--no-report", action="store_true",
        help="Skip writing the Markdown report file"
    )
    p.add_argument(
        "--report-dir", default=None,
        help="Directory for report files (default: hv-lint/reports/)"
    )
    args = p.parse_args()
    _cohorts.reject_expect_study_for_all(p, args)
    return args


def run_phase(phase_name: str, args: argparse.Namespace, cache_dir: str) -> tuple[int, str]:
    """Run a single phase and return (exit_code, captured_output)."""
    phase = PHASES[phase_name]
    script = phase["script"]
    if not script.exists():
        # A phase whose script is absent did not run: a failure, never a pass.
        msg = f"  ERROR: {script} not found -- this phase DID NOT RUN\n"
        print(msg, end="", file=sys.stderr)
        return 1, msg

    cmd = [sys.executable, str(script)]
    cmd.extend(["--cohort", args.cohort])
    cmd.extend(["--fail-on", args.fail_on])

    if phase["needs_cache"]:
        cmd.extend(["--cache-dir", cache_dir])
        # Only Phase 3 accepts the study pin; forwarding it to a phase that does not would turn
        # a version check into an argparse failure.
        if args.expect_study and phase_name == "phase3":
            cmd.extend(["--expect-study", args.expect_study])

    if args.hv_root:
        cmd.extend(["--hv-root", args.hv_root])

    # Phase 2 extras
    if phase_name == "phase2":
        if args.bdchm_schema:
            cmd.extend(["--bdchm-schema", args.bdchm_schema])
        elif args.bdchm_ref:
            cmd.extend(["--bdchm-ref", args.bdchm_ref])

    header = f"\n{'#'*70}\n  {phase['label']}\n{'#'*70}\n\n"
    print(header, end="")

    result = subprocess.run(cmd, capture_output=True, text=True)
    output = result.stdout + result.stderr

    # Print buffered output after phase completes
    print(output, end="")

    return result.returncode, header + output


def main() -> int:
    args = parse_args()
    timestamp = datetime.now()

    # Default cache-dir
    cache_dir = args.cache_dir or str(SCRIPT_DIR / "dbgap-cache")

    # Both rewriting modes at once: each stages its own write, and the two would report on one
    # run that neither may rewrite alone. Refuse before any phase runs.
    if _known_issues.both_modes_set():
        print(f"ERROR: {_known_issues.BOTH_MODES_MESSAGE}", file=sys.stderr)
        return 2
    # A rewrite is gated on the phase exit codes, which follow --fail-on: above "error" a stale
    # entry or an unlisted ERROR would not fail its phase, and the rewrite would land over it.
    rewriting = [v for v in (_known_issues.PRUNE_ENV, _known_issues.UPDATE_ENV)
                 if os.environ.get(v) == "1"]
    if rewriting and args.fail_on == "critical":
        print(f"ERROR: refusing {rewriting[0]}=1 with --fail-on critical: a rewrite lands only "
              f"from a run that fails on every ERROR. Drop --fail-on.", file=sys.stderr)
        return 2

    # The known-issue prune and baseline update modes run only under this flag: a phase or a
    # component started on its own may cover part of a cohort (hv-lint/_known_issues.py).
    os.environ["HVLINT_RUN_ALL"] = "1"
    # A prune is staged by the components and written here, only when every phase ran clean.
    stage: Path | None = None
    if os.environ.get(_known_issues.PRUNE_ENV) == "1":
        fd, name = tempfile.mkstemp(prefix="hvlint-prune-", suffix=".jsonl")
        os.close(fd)
        stage = Path(name)
        atexit.register(stage.unlink, missing_ok=True)
        os.environ[_known_issues.STAGE_ENV] = str(stage)
    # A baseline update is staged too: the phases rewrite a copy, and the copy replaces the
    # baseline only when every phase ran and passed. Each phase rewrites only the rows in its
    # own scope: a skipped phase re-derived none of its rows, and a failed one may have read a
    # defect it could not parse as absent and dropped its row.
    baseline: Path | None = None
    staged_baseline: Path | None = None
    if os.environ.get(_known_issues.UPDATE_ENV) == "1":
        baseline = _known_issues.baseline_path()
        fd, name = tempfile.mkstemp(prefix="hvlint-baseline-", suffix=".json")
        os.close(fd)
        staged_baseline = Path(name)
        atexit.register(staged_baseline.unlink, missing_ok=True)
        if baseline.is_file():
            staged_baseline.write_bytes(baseline.read_bytes())
        os.environ[_known_issues.BASELINE_ENV] = str(staged_baseline)

    # Propagate --hv-root
    if args.hv_root:
        os.environ["HV_ROOT"] = str(Path(args.hv_root).resolve())

    # Canonicalise the cohort to the casing its ingest directory uses, BEFORE any phase runs.
    # Never upper-case it: `get_ingest_dir` joins the token onto a path, and `COPDGENE-ingest`
    # resolves on a case-insensitive filesystem but not on the ubuntu-latest runner CI uses.
    # `all` in any case is forwarded as lowercase `all`: run_yamllint and check_quoting_rules
    # compare with exactly "all", and would otherwise look for an `ALL-ingest` directory.
    args.cohort = _cohorts.cohort_arg(args.cohort)

    # Report directory
    report_dir = Path(args.report_dir) if args.report_dir else REPORTS_DIR

    banner = (
        f"{'='*70}\n"
        f"HV-Lint: Running all phases for {args.cohort}\n"
        f"Cache: {cache_dir}\n"
    )
    if args.skip:
        banner += f"Skipping: {', '.join(args.skip)}\n"
    banner += f"{'='*70}\n"
    print(banner, end="")

    report_lines = [banner]
    results: dict[str, int] = {}

    for name in PHASES:
        if name in args.skip:
            skip_msg = f"\nSkipping: {PHASES[name]['label']}\n"
            print(skip_msg, end="")
            report_lines.append(skip_msg)
            continue
        rc, output = run_phase(name, args, cache_dir)
        results[name] = rc
        report_lines.append(output)

    # Summary
    summary = io.StringIO()
    summary.write(f"\n{'='*70}\n")
    summary.write("HV-Lint: Final Summary\n")
    summary.write(f"{'='*70}\n")
    for name, rc in results.items():
        status = "PASSED" if rc == 0 else "FAILED"
        summary.write(f"  {PHASES[name]['label']:.<55} {status}\n")

    failed = [n for n, rc in results.items() if rc != 0]
    if failed:
        summary.write(f"\n{len(failed)} phase(s) failed.\n")
    else:
        summary.write("\nAll phases passed.\n")

    if stage is not None:
        os.environ.pop(_known_issues.STAGE_ENV, None)
        refusals: list[str] = []
        n_entries = n_rows = 0
        if failed:
            refusals.append(f"{len(failed)} phase(s) failed ({', '.join(failed)})")
        # A skipped phase proved nothing fixed, and a phase that ran can read a defect it
        # cannot parse as absent, which only the skipped phase would have reported.
        skipped = [n for n in PHASES if n in args.skip]
        if skipped:
            refusals.append(f"{len(skipped)} phase(s) skipped ({', '.join(skipped)})")
        removed: list[str] = []
        try:
            # a truncated stage line (a component killed mid-append) refuses, never crashes
            removed = _known_issues.staged_removed(stage)
            if not refusals:
                n_entries, n_rows, refusals = _known_issues.apply_staged_prune(stage)
        except ValueError as exc:   # unreadable stage, or a staged entry the prune cannot delete
            refusals.append(str(exc))
        stage.unlink(missing_ok=True)
        # Every entry or row pruned because its file or block is gone is named in the log: a
        # removal must read as a removal in the PR, never as a fix.
        if removed and not refusals:
            summary.write(f"\nREMOVED, not fixed ({_known_issues.PRUNE_REMOVED_ENV}=1): "
                          f"{len(removed)} entry/row(s) whose file or block no longer exists, "
                          f"appended to hv-lint/baselines/removed.yaml:\n")
            for d in removed:
                summary.write(f"  - {d}\n")
        if refusals:
            summary.write("\nPrune REFUSED, nothing written: " + "; ".join(dict.fromkeys(refusals))
                          + ". A prune removes only what a run where every phase passes proves "
                          "fixed.\n")
            failed = failed or ["prune"]
        else:
            summary.write(f"\nPrune applied: {n_entries} known-issue entr"
                          f"{'y' if n_entries == 1 else 'ies'} and {n_rows} baseline row(s) "
                          f"removed.\n")

    if staged_baseline is not None and baseline is not None:
        os.environ[_known_issues.BASELINE_ENV] = str(baseline)
        update_refusals: list[str] = []
        if failed:
            update_refusals.append(f"{len(failed)} phase(s) failed ({', '.join(failed)})")
        skipped = [n for n in PHASES if n in args.skip]
        if skipped:
            update_refusals.append(f"{len(skipped)} phase(s) skipped ({', '.join(skipped)})")
        if update_refusals:
            summary.write("\nBaseline update REFUSED, nothing written: "
                          + "; ".join(update_refusals)
                          + ". An update rewrites the baseline only from a run where every "
                          "phase ran and passed.\n")
            failed = failed or ["update"]
        else:
            new = staged_baseline.read_bytes()
            changed = not baseline.is_file() or baseline.read_bytes() != new
            if changed:
                baseline.write_bytes(new)
            summary.write(f"\nBaseline update applied: {baseline.name} "
                          f"{'rewritten' if changed else 'unchanged'}.\n")
        staged_baseline.unlink(missing_ok=True)

    summary_text = summary.getvalue()
    print(summary_text, end="")
    report_lines.append(summary_text)

    # Write report file
    if not args.no_report:
        report_dir.mkdir(parents=True, exist_ok=True)
        cohort_label = args.cohort.upper()
        ts = timestamp.strftime("%Y-%m-%dT%H%M")
        phases_run = "-".join(
            f"P{n[-1]}" for n in PHASES if n not in (args.skip or [])
        )
        report_name = f"hv-lint-{cohort_label}-{phases_run}-{ts}.md"
        report_path = report_dir / report_name

        with open(report_path, "w", encoding="utf-8") as f:
            f.write(f"# HV-Lint Report: {cohort_label}\n\n")
            f.write(f"**Date:** {timestamp.strftime('%Y-%m-%d %H:%M')}\n")
            f.write(f"**Cohort:** {cohort_label}\n")
            f.write(f"**Phases:** {phases_run}\n")
            f.write(f"**Fail-on:** {args.fail_on}\n\n")
            f.write("```\n")
            f.write("".join(report_lines))
            f.write("```\n")

        print(f"\nReport written to: {report_path}")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
