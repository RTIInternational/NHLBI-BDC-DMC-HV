# HV-Lint -- Local Run Guide

How to run HV-Lint locally against your branch before submitting a PR.

---

## Prerequisites

| Requirement | Details |
|---|---|
| Python 3.12 or 3.13 | On 3.14 Phase 2 uses the frozen key sets and check 2.12 cannot run (see Warnings below) |
| The CI versions | pyyaml, yamllint, linkml-runtime, linkml-map and pytest, each pinned in `hv-lint/requirements-lint.in` (the only place they are written; CI and the setup below install the hashed lock, Reference A12) |
| dbGaP indexes present | `hv-lint/dbgap-cache/*.json.gz` (committed -- no action needed unless updating) |

> **Tip**: Use the HV repo's existing venv if one exists: `.venv/Scripts/Activate.ps1` (Windows) or `source .venv/bin/activate` (Linux/Mac).

---

## One-time setup: create venv and install deps
    python -m venv .venv
    .venv\Scripts\Activate.ps1
    pip install --require-hashes -r hv-lint/requirements-lint.txt

The lock is universal (Reference A12): the same hashed install CI runs works on Windows, Linux and macOS, pytest included.

---

## Quick Start

From the HV repo root:

```bash
# Run ALL phases for a cohort:
python hv-lint/run_all.py --cohort WHI

# Run all phases, skip Phase 2 (offline -- no network needed):
python hv-lint/run_all.py --cohort WHI --skip phase2

# Run all phases for every cohort:
python hv-lint/run_all.py
```

Replace `WHI` with any cohort name. The `--cache-dir` is auto-detected from the script location -- no need to specify it.

### Running Individual Phases

If you only need one phase:

```bash
python hv-lint/phase-1/run_phase1.py --cohort ARIC
python hv-lint/phase-2/run_phase2.py --cohort ARIC
python hv-lint/phase-3/run_phase3.py --cohort ARIC
python hv-lint/phase-5/run_phase5.py --cohort ARIC
python hv-lint/phase-6/run_phase6.py --cohort ARIC
```

---

## Phase-by-Phase

### Phase 1 -- YAML Structural & Formatting

No external data required. Checks syntax, duplicate blocks, inline comments, typos, cross-block consistency, cross-file PHT visit labels.

```bash
python hv-lint/phase-1/run_phase1.py --cohort ARIC --fail-on error
```

### Phase 2 -- BDC-HM Model Conformance

Fetches the BDCHM schema from GitHub at runtime (requires network). Checks key names, slot/class validity, required slots, object derivation structure, CURIE format, enum membership, required slots that can come out null, identifiers neither derived nor minted (the cohort's `_ids.yaml`), PHV deduplication.

```bash
python hv-lint/phase-2/run_phase2.py --cohort ARIC --fail-on error

# Pin schema version:
python hv-lint/phase-2/run_phase2.py --cohort ARIC --bdchm-ref v1.2.0

# Use local schema:
python hv-lint/phase-2/run_phase2.py --cohort ARIC --bdchm-schema path/to/bdchm.yaml
```

### Phase 3 -- dbGaP Cross-Reference

Requires the compressed indexes in `hv-lint/dbgap-cache/`. Checks PHV/PHT existence, membership, value_mappings completeness, type compatibility, unit conversion, phantom codes, and more.

```bash
python hv-lint/phase-3/run_phase3.py --cohort ARIC --fail-on error
```

### Phase 5 -- Visit Structure Validation

Cross-file validation of the cohort's Visit blocks (in any spec file; `visit.yaml` by convention) against all measurement/condition files. Checks visit ID uniqueness, referential integrity, uuid5 compliance, collection interval mismatches.

```bash
python hv-lint/phase-5/run_phase5.py --cohort ARIC --fail-on error
```

### Phase 6 -- Study-Guide Conformance

No network; reads the study guides in `study_guide_VT/`. Checks that every concept code a spec writes is in the guide and belongs to a concept of that file, units against the concept's `target_unit`, HISTORICAL on permanent conditions, observation-set membership, and that the guide and Phase 2 pin one BDC-HM. Also checks the study-profile files of each `phs######.v#` study folder (6.8).

```bash
python hv-lint/phase-6/run_phase6.py --cohort ARIC --fail-on error

# Another guide directory:
python hv-lint/phase-6/run_phase6.py --cohort ARIC --guides-dir path/to/study_guide_VT

# Every finding as a TSV (rule, cohort, file, block, slot, code, guide concepts, output files):
python hv-lint/phase-6/validate_guide_conformance.py --inventory phase6.tsv
```

---

## CLI Options

| Option | Applies to | Description |
|---|---|---|
| `--cohort <NAME>` | All phases | ARIC, CARDIA, CHS, COPDGene, FHS, HCHS, JHS, MESA, SPIROMICS, WHI, or `all` |
| `--fail-on <level>` | All phases | Exit code threshold: `critical`, `error`, `high`, `warning`, `info` (default: `error`) |
| `--skip <component>` | All phases | Skip one or more sub-components by name |
| `--bdchm-ref <ref>` | Phase 2 | Git ref for BDCHM schema (default: the pinned `BDCHM_REF` in `phase-2/validate_model_conformance.py`) |
| `--bdchm-schema <path>` | Phase 2 | Local schema file (overrides `--bdchm-ref`) |
| `--cache-dir <path>` | Phase 1 (1.8 / 1.14 only), 3, 5, run_all | Path to index directory (default: auto-detected from script location) |
| `--hv-root <path>` | All phases | Override HV repo root detection |
| `--guides-dir <path>` | Phase 6 | Study-guide directory (default: `<HV root>/study_guide_VT`) |

---

## Updating dbGaP Indexes

The compressed indexes in `hv-lint/dbgap-cache/` are committed to the repo so CI works without NCBI access. To update them (e.g., after a dbGaP version bump):

```bash
# Full refresh (fetches source XML from NCBI, builds all indexes):
python hv-lint/update_data.py

# Single cohort:
python hv-lint/update_data.py --cohort aric

# Rebuild from already-fetched source data:
python hv-lint/update_data.py --build-only

# See what's currently cached:
python hv-lint/update_data.py --summary
```

See [MAINTENANCE.md](MAINTENANCE.md) for full documentation on version bumps, new cohort onboarding, and troubleshooting.

---

## Known Issues and the WARNING Baseline

CI fails on every ERROR that `hv-lint/baselines/known_issues.yaml` does not list, on a listed entry that no
longer matches, and on any change to the WARNING fingerprints in `hv-lint/baselines/warning_baseline.json`
(HV-Lint-Reference A7).

```bash
# Your PR fixed listed defects or WARNINGs: remove exactly those entries and rows (never adds)
HVLINT_PRUNE=1 python hv-lint/run_all.py --cohort all

# Your PR changes WARNINGs on purpose: rewrite the baseline, then review its diff
HVLINT_UPDATE_BASELINE=1 python hv-lint/run_all.py --cohort all
```

An unlisted ERROR prints the `known_issues.yaml` line that would list it; fill in `issue` and
`status` only when the defect is tracked in an issue. The line carries the finding's `severity`,
the highest severity the entry accepts (ERROR when absent): a matching finding that gets worse
stays loud and adds a `KI` ERROR printing the entry with the new severity to accept in the PR. Both commands refuse a `--file` run, a
component run on its own, and `--fail-on critical` (exit 2 before any phase runs). Both also refuse a run with `--skip` or a failed phase: each writes only from a run in which
every phase ran and passed. Neither writes from a run in which a check did not run (a spec that does not parse, a
missing dbGaP index): fix that first. A check that did not run cannot be listed as a known issue.

The baseline update never accepts a new finding of a rule that reports a lost or unlinked record
(1.0, 1.8, 2.0, 2.4, 3.9, 3.15, 5.2, 5.12). It prints the `known_issues.yaml` line to add instead,
so accepting one names the issue that tracks it.

## Expected Warnings (Not Errors)

### Phase 2: Frozen key-set warning

On Python 3.14, `linkml_map` fails to import due to a `pint`/`ucumvert` incompatibility. Phase 2 falls back to frozen key constants from linkml-map. The key checks are still reliable, but check 2.12 needs linkml-map and reports one ERROR ("check 2.12 did not run"):

```
WARNING: linkml_map import failed ... Using frozen key sets from linkml-map.
```

### Phase 2: Schema fetch failure

If you are offline or `raw.githubusercontent.com` is unreachable, Phase 2 cannot load the BDCHM schema. Use `--bdchm-schema` to point at a local copy.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Phase 3: many "PHT not found" / "PHV not found" | Index is older than the YAML files | Rebuild with `python hv-lint/update_data.py --build-only` |
| `ModuleNotFoundError: No module named 'linkml_runtime'` | Missing dependency | `pip install linkml-runtime` in your venv |
| Phase 3: `No YAML files found` | Wrong working directory | Run from the HV repo root |
| Phase 2: `OBA:VTxxxxxxx` flagged | VT (Vertebrate Trait) terms incorrectly prefixed with `OBA:` | Review and correct the ontology prefix |

---

## Full Rule Reference

See [HV-Lint-Reference.md](HV-Lint-Reference.md) for the complete rule catalog, assumptions, severity definitions, and lint gap log.
