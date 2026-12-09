"""Rebuild the v2 guides from v1 (git a5b70b39) end to end: migrate -> loss check (Concepts/Variables cells) -> merge fixes -> apply prose (sentence ledger).

    python study_guide_VT/_migration/run_migration.py --bdchm <path to BDC-HM yaml> [--v1-rev REV | --v1-dir DIR]

--v1-rev / --v1-dir go to both migrate.py and loss_check.py, so the loss check reads the v1 the migration read.
"""
import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
v1 = ap.add_mutually_exclusive_group()
v1.add_argument("--v1-rev")
v1.add_argument("--v1-dir")
ap.add_argument("--bdchm", required=True, help="local bdchm.yaml at the manifest.tsv bdchm_ref")
args = ap.parse_args()
v1_args = ["--v1-rev", args.v1_rev] if args.v1_rev else ["--v1-dir", args.v1_dir] if args.v1_dir else []
bdchm_args = ["--bdchm", args.bdchm]
for step in (["migrate.py", *v1_args, *bdchm_args], ["loss_check.py", *v1_args], ["merge_fixes.py"], ["apply_prose.py"]):
    print(f"== {step[0]}", flush=True)
    subprocess.run([sys.executable, "-I", str(HERE / step[0]), *step[1:]], check=True)
