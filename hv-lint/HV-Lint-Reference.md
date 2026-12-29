# HV-Lint: Automated YAML Validation for the HV Repository

**Scope**: All transformation specification files in the study folders of `priority_variables_transform/` -- `<COHORT>-ingest/` or `phs######.v#/` (A11)

---

## Quick Start

- **Run lint**: See [LOCAL-RUN-GUIDE.md](LOCAL-RUN-GUIDE.md) for step-by-step CLI instructions
- **Update dbGaP indexes**: See [MAINTENANCE.md](MAINTENANCE.md) for data refresh procedures
- **Dependencies**: PyYAML, yamllint (core); linkml-runtime (Phase 2 schema validation); linkml-map (Phase 2 check 2.12); requests-cache (optional, data fetch only)

---

## What Is HV-Lint?

HV-Lint is the automated static analysis layer for HV repository YAML files. It catches mechanical errors before merge via CI (GitHub Actions), complementing expert-driven review (HV-Audit) that handles checks requiring domain knowledge and human judgment.

### Design Principle: Schema-Driven Validation

HV-Lint validates against **authoritative schemas** (linkml-map model, BDCHM) rather than maintaining static lists of known typos. This means:

- New typos and errors are caught automatically -- no need to update the validator
- Schema changes propagate automatically -- if BDCHM adds or renames slots, validation updates for free
- The only explicit patterns are dbGaP accession format and within-cohort consistency (no schema to validate against)

---

## Architecture

HV-Lint is organized into phases with increasing data requirements (Phase 4 is planned):

| Phase | Name | Data Required | Status |
|-------|------|--------------|--------|
| **Phase 1** | YAML Structural & Formatting | YAML files only | Active |
| **Phase 2** | BDC-HM Model Conformance | YAML files + BDCHM/linkml-map schemas | Active |
| **Phase 3** | dbGaP Structure & Cross-Reference | YAML files + dbGaP PHV indexes | Active |
| **Phase 4** | Regression Detection | Phase 1-3 outputs + git diff | Planned |
| **Phase 5** | Visit Structure Validation | YAML files (the cohort's Visit blocks) + dbGaP PHV and detail indexes | Active |
| **Phase 6** | Study-Guide Conformance | YAML files + the study guides in `study_guide_VT/` (no network) | Active |

### dbGaP Cache Architecture

Phases 3 and 5, and Phase 1's rules 1.8 and 1.14, use **compressed JSON indexes** (committed in `hv-lint/dbgap-cache/`) instead of raw XML. The artifacts are named by **study release**, not by cohort, so two releases of one study can sit side by side:

1. **Basic index** (`<phs######>.<v#>.json.gz`, e.g. `phs000280.v8.json.gz`) -- maps each base PHV to base PHT. Used by rules 3.1-3.5 and by Phase 5 checks 5.3 and 5.4.
2. **Extended detail index** (`<phs######>.<v#>_detail.json.gz`) -- adds variable name, type, unit, description, coded values, and collection interval (`coll_interval`). Used by rule 1.8's overlap justification, rules 3.9-3.18, and 5.8.
3. **Value-count index** (`<release>_stats.json.gz`, e.g. `phs000287.v7_stats.json.gz`) -- for every variable the var_report non-null count `n` (absent when the var_report has no `<stat>`: unknown, never 0), and for each coded variable the count of each observed code (`c`) (dbGaP's published aggregate summaries; no participant data). Used by rules 3.9, 3.15, 3.17, 3.18, 3.19, 5.1, 5.2 and 5.12. Built by `hv-lint/build_phv_stats_index.py` from the `*.var_report.xml` files of the pinned release (~1.4 MB for all cohorts); a variable whose table has no var_report has no entry, so its n is unknown, not 0; `update_data.py` does not fetch var_reports yet.
4. **`manifest.json`** -- one entry per release key: cohort, study, study version, PHV and PHT counts, source directory and build date, plus an `artifacts` record per file (its sha256 and PHV/PHT counts), the `_stats` and `_tables` files included. The index builders and `build_phv_stats_index.py` write it; it is the only record of which release a file holds. Every cache read goes through `_cohorts.load_cache_artifact`, which fails closed when a file's bytes or counts differ from its record -- a release label alone cannot catch another release's file copied over this one's name. Per-release counts live there, not in this document.

**Which release is linted** is the cohort's *declared* release: for a `<COHORT>-ingest/` folder, `current_version` in `hv_dataqc/cache_fetcher/manifests/_manifest-<cohort>.yaml`; for a `phs######.v#/` folder, the folder name itself, whatever any fetch manifest declares (A11). An accession folder's cache is the artifact keyed by exactly that release; no other key stands in for it. Phases 3 and 5 and Phase 1's `check_cross_file_pht_consistency.py` (1.8, 1.14) compare it with the cache's manifest entry before reading the index (`_cohorts.release_check_error`), and the run fails, **regardless of `--fail-on`**, when:

- the manifest records a different release, or has no entry for the key;
- the cohort declares no release;
- the index is missing, or (Phase 5) no `--cache-dir` was given.

Phase 5 reports each of these as an ERROR finding that names the checks that did not run. A cache for a release no cohort declares (e.g. ARIC `phs000280.v9` next to the declared v8) is kept but never loaded.

Indexes are committed to this repo (4.66 MB as committed: 0.51 MB basic, 4.15 MB detail) so CI and contributors can run lint without fetching from NCBI. To rebuild: `python hv-lint/update_data.py --build-only`.

### File Inventory

| File | Phase | Purpose |
|------|-------|---------|
| `hv-lint/_paths.py` | -- | Shared path resolution (supports `HV_ROOT` env var and `--hv-root` override); `spec_files` lists the YAML files linkml-map reads (`*.yaml` and `*.yml`, recursively, mirroring `spec_merge.resolve_spec_paths`); `is_spec_file` tells a transform spec from a cohort's `_`-prefixed settings-only file; `cohort_of_path` names a file's cohort (A11) |
| `hv-lint/_http.py` | -- | Self-contained HTTP caching layer for data fetching |
| `hv-lint/_cohorts.py` | -- | The one cohort resolver: `--cohort` spelling -> study folder, declared release -> cache key, accession -> cohort name for cohort-keyed rules, manifest provenance and the release check |
| `hv-lint/changed_cohorts.py` | -- | CI's Detect step: changed paths -> the study tokens they touch (A11) |
| `hv-lint/_known_issues.py` | all | Known issues, stale-entry check and WARNING ratchet, called by every component (A7) |
| `hv-lint/baselines/known_issues.yaml` | all | One entry per known ERROR finding, each with its issue and status (A7) |
| `hv-lint/baselines/warning_baseline.json` | all | WARNING count per rule and cohort, ratcheted (A7) |
| `hv-lint/_visit_ids.py` | 1, 3, 5 | ast enumerator of id / associated_visit / associated_participant values (1.8, 5.1, 5.2, 5.11); the `Collected in:` interval parse (1.8, 5.8) |
| `hv-lint/_expr.py` | all | ast readers for `expr` / `filter_rows` strings and the shared evaluator (`parse`, `holds`, `filter_admits`) |
| `hv-lint/_derivations.py` | all | Class-derivation parsing in every form linkml-map loads (`iter_class_derivations`), the every-depth slot walker, and the one source-precedence table (`SOURCE_KEYS`, `winning_source`) |
| `hv_dataqc/cache_fetcher/manifests/_manifest-<cohort>.yaml` | -- | Cohort version pins (study IDs, data versions) — single source of truth shared with hv_dataqc |
| `hv-lint/update_data.py` | -- | Fetch FTP data dictionaries + build both indexes and the manifest (single entry point) |
| `hv-lint/.yamllint` | 1 | yamllint configuration |
| `hv-lint/phase-1/run_phase1.py` | 1 | Phase 1 manager -- orchestrates all sub-components |
| `hv-lint/phase-1/validate_yaml_structure.py` | 1 | Structural checks (1.1-1.5, 1.7, 1.9, 1.10, 1.11, 1.13) |
| `hv-lint/phase-1/run_yamllint.py` | 1 | yamllint wrapper; a `# yamllint disable` directive in a spec is an error (the repo config is the only duplicate-key guard) |
| `hv-lint/phase-1/check_quoting_rules.py` | 1 | Issue #387 quoting rule checker |
| `hv-lint/phase-1/check_cross_block_consistency.py` | 1 | Cross-block slot consistency (1.6) |
| `hv-lint/phase-1/check_cross_file_pht_consistency.py` | 1 | Cross-file PHT visit label consistency (1.8); visit label vs dbGaP exam (1.14) |
| `hv-lint/phase-1/check_cross_file_duplicates.py` | 1 | Cross-file identical blocks (1.12) |
| `hv-lint/phase-2/run_phase2.py` | 2 | Phase 2 manager -- orchestrates model conformance and PHV dedup |
| `hv-lint/phase-2/validate_model_conformance.py` | 2 | BDC-HM model conformance checks (2.1-2.7, 2.5b, 2.10, 2.12, 2.14, 2.15) |
| `hv-lint/phase-2/check_phv_dedup.py` | 2 | PHV deduplication check (2.8) |
| `hv-lint/phase-3/run_phase3.py` | 3 | Phase 3 manager -- orchestrates all dbGaP cross-reference and semantic checks |
| `hv-lint/phase-3/validate_dbgap_crossref.py` | 3 | dbGaP cross-reference checks (3.1-3.5) |
| `hv-lint/phase-3/validate_semantic.py` | 3 | Semantic validation (3.9, 3.10, 3.12, 3.14-3.16, 3.19) |
| `hv-lint/phase-3/check_value_semantic.py` | 3 | Value-mapping label/OMOP semantic check (3.11) |
| `hv-lint/phase-3/check_status_semantic.py` | 3 | Status-slot polarity and follow-up checks (3.17, 3.18) |
| `hv-lint/build_phv_stats_index.py` | -- | Builds compressed value-count indexes from var_report files; `--tables` builds the table-name index (`<release>_tables.json.gz`, FHS for rule 1.8 and MESA for rule 1.14) |
| `hv-lint/build_phv_index.py` | -- | Builds release-keyed PHV-to-PHT indexes from FTP data_dict.xml files |
| `hv-lint/build_phv_detail_index.py` | -- | Builds extended PHV detail indexes from FTP data_dict.xml files |
| `hv-lint/phase-5/run_phase5.py` | 5 | Phase 5 manager -- orchestrates visit structure validation |
| `hv-lint/phase-5/validate_visit_structure.py` | 5 | Visit structure checks (5.0-5.4, 5.6, 5.8-5.12; 5.5 and 5.7 removed) |
| `hv-lint/phase-6/run_phase6.py` | 6 | Phase 6 manager -- orchestrates study-guide conformance |
| `hv-lint/phase-6/validate_guide_conformance.py` | 6 | Study-guide conformance checks (6.0-6.6); `--inventory <file>` writes every finding to a TSV |
| `hv-lint/phase-6/validate_study_profile.py` | 6 | Study-profile files of a `phs######.v#` study folder (6.8) |
| `hv-lint/tests/` | -- | pytest suite (`python -m pytest hv-lint/tests/`) for the resolver, builders, visit-id enumerator, each rule on its known cases, known issues, and the validator entry points |

---

## Assumptions & Design Decisions

### A1: BDCHM Schema Is Fetched at Runtime

Phase 2 loads the BDCHM schema directly from GitHub via URL at validation time, at the commit pinned in `BDCHM_REF` (`hv-lint/phase-2/validate_model_conformance.py`, a full SHA of an HM release tag; that constant is the only place the schema version is written); `--bdchm-ref` overrides it for one run. Phase 2 is enforced and its WARNINGs are ratcheted, so the ref is pinned: a live `main` would let an upstream schema commit fail every HV PR. To bump it, change `BDCHM_REF` in an HV PR, run `HVLINT_UPDATE_BASELINE=1 python hv-lint/run_all.py --cohort all`, and review the known-issue and baseline changes in the same PR.

- **Implication**: CI requires network access to `raw.githubusercontent.com`
- **Override**: `--bdchm-schema /path/to/local/bdchm.yaml` for offline/locked validation

### A2: linkml-map Model Fields -- Live Import, Frozen Fallback Local Only

`_derive_valid_keys()` in `validate_model_conformance.py` attempts a **live import** of `linkml_map.datamodel.transformer_model` at runtime to get valid key sets. If the import fails, it falls back to **frozen constants** -- the `model_fields` of linkml-map, the version the lock pins (A12) -- and prints a `WARNING:` naming the real exception (`linkml_map import failed: <type>: <message>`). `hv-lint/tests/test_model_keys.py` fails if the installed model has a key the frozen sets lack, so the fallback cannot report a valid key as CRITICAL. Check 2.12 evaluates expressions with linkml-map and has no fallback: when the import fails it does not run and reports one ERROR saying so.

**Why the import can fail:** `linkml-map` is not installed, or it crashes on import (on Python 3.14, `ObjectTransformer` raises `KeyError: 'millimeter_Hg'` from ucumvert/pint; the HV repo's `pyproject.toml` pins `requires-python = ">=3.12,<=3.13"` for this reason).

| Environment | Behavior |
|---|---|
| CI (`GITHUB_ACTIONS=true`; the lint job installs the locked `linkml-map`, A12) | Live import. If it fails, Phase 2 exits 1 with `ERROR: linkml_map import failed ...` before any check |
| Local, `linkml-map` importable | Live import |
| Local, import fails | Frozen constants (the locked version's model fields), with the WARNING above; 2.12 reports that it did not run |

**Action required if `linkml-map` is upgraded:** change its pin in `hv-lint/requirements-lint.in`, recompile the lock (A12), and update the frozen constants in `validate_model_conformance.py` and this note.

### A3: HV Extensions (`value`, `object_derivations`) Are Valid Keys

Two keys used in HV YAML files are **not** in the base `linkml-map` model but are treated as valid:

- `value` -- used for static value assignment (e.g., `value: "OMOP:38003563"`)
- `object_derivations` -- used for nested object structure (e.g., `Quantity` inside `value_quantity`)

These are included in `VALID_SLOT_DERIVATION_KEYS` and will not trigger CRITICAL findings.

### A4: PHV/PHT Format Assumptions

- **PHV**: Exactly `phv` followed by 8 digits (e.g., `phv00098579`). Version suffix (`.v7.p3`) is stripped during index building.
- **PHT**: Exactly `pht` followed by 6 digits (e.g., `pht001440`). Version suffix stripped.

### A5: dbGaP Indexes Are Built from Release-Stamped FTP Data Dictionaries

`build_phv_index.py` and `build_phv_detail_index.py` read the FTP `*.data_dict.xml` files, whose names carry the `phs######.v#.pht######.v#.` prefix dbGaP stamps on each one. That prefix is how a built artifact knows its release, and the builders record it in `manifest.json`.

- **Assumption**: every data dictionary in one source directory names the same `phs######.v#`; a directory that names more than one release is refused rather than merged.
- **Not read**: the CGI variable list (`GetListOfAllObjects.cgi` / `variables.xml`). It carries no release, so a copy left from an earlier release would make the index a union of two.
- **Assumption**: Stripping the version suffix (`.vN.pN`) yields the canonical accession

### A6: A Bare PHV Reads Its Own or an Enclosing Table; Every Other Table Is Read Qualified

linkml-map builds a nested class's row by merging the enclosing class's row with the nested table's row (`ObjectTransformer._derive_nested_objects` -> `_merge_rows`); a nested class with no `populated_from` inherits its parent's (`spec_normalizer._inherit_pf_in_slots`). So a BARE `{phv}` / `populated_from: phv` reads a column of the class's own table or of any enclosing class's table. The production source schema declares every column as a global slot (dm-bip runs `schemauto generalize-tsvs`), so the type check a bare name passes through (`induced_slot`, from `_resolve_fk_or_literal` and `Bindings.__getitem__` -> `dynamic_object`) accepts an enclosing-table column; linkml-map's pre-flight still logs a warning for it, and a source schema with class-local `attributes:` would raise "No such slot ... as an attribute of <nested table>" instead. Two exceptions: a table that appears twice in the chain (outer A, middle B, inner A) has its columns marked ambiguous by the merge, and a bare read of one raises; and any other table's column is not in the row -- None in an `expr` (one log line; an error under `--strict`), None or a raise in a `populated_from`. A declared `joins` entry adds no bare column. Every other table is read QUALIFIED, `{pht.phv}`: through the enclosing merged rows (`MergedRow.rows_by_table`) or a join linkml-map synthesizes on `dbGaP_Subject_ID`. Measured 2026-12-09 on synthetic rows under both source-schema shapes. A nested object is emitted only for a participant with a row in the nested table, whichever table its slots read.

### A7: Known Issues Are Written Down, One Entry per Finding

Every phase fails CI on ERROR (`.github/workflows/hv_lint.yml`). A known finding is not skipped and not downgraded by its rule: it is listed in `hv-lint/baselines/known_issues.yaml`, one entry per finding, read by `hv-lint/_known_issues.py` in every component. An entry names its finding by **fingerprint**, never by a count or a block's position:

- `rule`; `file` (relative to the transform directory from the study folder on -- `FHS-ingest/afib.yaml`, `phs001119.v1/afib.yaml` -- or the study folder alone, `FHS-ingest/`, for a finding about a whole cohort, such as a cohort with no Visit block or a check that did not run). The cohort is the outermost study folder below the transform directory (`_paths.cohort_of_path`, A11), so a checkout that itself lives under a directory named like one has the same fingerprints;
- `block`: the block's content identity, `Class@pht:phvs`. The phvs are those its slots read, minus `id`, `associated_*`, `age_*`, the keys of `joins:`, and any phv that only its `filter_rows` reads (a filter selects rows; it is not what the record measures, so adding or tightening one does not re-key the block). A phv the filter shares with a slot stays. A Visit block is identified by its `id` labels; a block that reads no phv, such as ResearchStudy, by its literal `name` -- `ResearchStudy@pht003099:name~Framingham Heart Study` -- or `-` when it has none, so adding a slot does not re-key it. Inserting or deleting another block leaves it unchanged, and so does fixing a participant seed. Blocks of one file that still collide are told apart by the phvs only their filters read, `...~filter:phv1,phv2`, when any block of the colliding group has such a phv; every member of that group carries the suffix (`~filter:-` for one with none), so deleting one never hands its identity, or its entries, to another. Blocks that still collide get `#2`, `#3` in file order. Only the identity drops a filter-only phv: `_known_issues.value_phvs` (rule 1.14's evidence, 3.19's source variables) still includes it;
- `message`: the finding's message with unquoted numbers (row counts, block numbers, shares) replaced by `#`. Quoted codes, labels and expressions stay, so two reasons are two findings (5.1 quotes its age expressions, in double quotes when an expression holds a single quote, so `* 365` and `* 12` differ). A single quote opens or closes a quoted run only beside a non-word character, so an apostrophe never pairs with a real quote.

Each entry also carries the `issue` that tracks it, a `status` and the `severity` it accepts:

- `defect` -- real; the fix is tracked in the issue;
- `dbgap-error` -- the mapping is right and the dbGaP label or dictionary is wrong (ARIC ECGMI32/41);
- `false-positive` -- the rule is wrong here; `note` says why;
- `pending` -- a curator decision is open in the issue; nothing is decided yet.

**An entry accepts a severity, not a finding at any severity.** `severity` is the highest severity the entry accepts, in the order CRITICAL > ERROR > HIGH > WARNING > INFO; an entry without one accepts ERROR. A matching finding at or below that severity is reported at INFO. A matching finding above it keeps its severity, and the run adds a `KI` ERROR, "known issue #N got worse: accepted S, now S2", which prints the entry line with the new severity to use if the escalation is accepted in the PR. The entry is matched, so it is not also reported stale, and the finding is not also reported as a new WARNING. The message fingerprint masks counts and shares, so a WARNING that crosses its rule's ERROR threshold (3.9 at half the slot) has the same fingerprint; without the accepted severity, an entry written for the WARNING would silence the ERROR. A prune refuses to run beside a known issue that got worse. Every entry line HV-Lint prints (for an unlisted ERROR, or for a lost-or-unlinked WARNING the baseline refuses) carries the finding's severity, and the prune deletes whole lines, so it keeps the severity of every entry it leaves. The CI silencing summary lists an entry whose severity changed as added (a new decision), and reads an entry without a severity as ERROR, so writing that default out is no change.

Each entry is one line, a flow mapping, on a line of its own starting `- ` at column 0 of a block list (`- {rule: ..., file: ..., ...}`). The prune deletes entries line by line, so any other shape is rejected when the file is read: a block-style (multi-line) entry and an indented item (with its line number), and a one-line flow list (`[{...}, {...}]`). An empty `known_issues.yaml`, and an empty or `null` `warning_baseline.json`, read as empty.

A matching finding within the entry's severity is reported at INFO with `[known issue #N, status]` appended. An ERROR with no entry prints the exact line to add. What keeps the list honest, each an ERROR:

- **stale entry** (`KI`): an entry for a rule the component ran, on a file it scanned (or a cohort it ran in full, for a cohort-level entry), that matches nothing -- the issue is fixed -- or that matches only an INFO finding, which needs no entry because INFO never fails a run or enters the ratchet. That happens when a rule learns the case itself, as 3.9 does for a cohort missing code (below); the message says "its finding is INFO now", and the prune removes it;
- **removed entry or row** (`KI` / `RATCHET`): one that matches nothing because its file no longer exists (deleted or renamed), or because no block of its file still has its class and table (deleted, moved to another file, or repointed to another table), or because no block of its file still reads any phv its block identity names (one of several blocks on a table deleted), or because no block still filters on the phvs its `~filter:` suffix names, or -- for a Visit block, whose identity names labels rather than phvs -- because no Visit block of its file on the same table still emits any label it names, or because its whole cohort directory no longer exists. A file or a cohort directory counts as deleted only under the transform root of the repo that holds `known_issues.yaml`, and a cohort directory with no spec file in it counts as deleted. A staged tree (the AI repo's lint stage copies some files of one cohort) lacks the other files and cohorts by design, so their entries and rows stay out of scope there. That is lost data, not a fix, so it is reported as "file removed" / "block removed" / "cohort removed" and a plain prune refuses it. A block whose identity changed but still reads one of those phvs (a 3.5 fix qualifies or joins on it; a repoint keeps the source) counts as fixed. So does a block that names no phv (`Class@pht:name~X` or `Class@pht:-`) when the file now has `Class@:name~X` -- the same items with no table: it dropped its `populated_from`, which a literal-only block (ResearchStudy) does not need. Deleting one of two such blocks on different tables, or of two same-name blocks on different tables, and repointing one to another table, still read as removed. An entry for the k-th of several identical blocks (`X#k`) whose file now has fewer than k blocks with identity `X` is removed: one of the identical blocks was deleted, and the survivors keep `X` .. `X#(k-1)`. The count compares identities without their `~filter:` tie-break, so adding or editing a filter on one of the identical blocks (which gives every member of the group a `~filter:` suffix) reads as a fix, not a removal. Two gaps remain until a base-vs-head inventory (gate review B2): deleting a block whose phvs another block of the file also reads still reads as fixed (as does dropping a nested observation from a Set that stays), and a fix that replaces a block's only value phv reads as removed;
- **new WARNING** (`RATCHET`): a WARNING or HIGH fingerprint that `hv-lint/baselines/warning_baseline.json` does not list. The ratchet compares fingerprints, so fixing one WARNING and adding another of the same rule fails;
- **fixed WARNING** (`RATCHET`): a baseline fingerprint, in scope, that no finding has;
- **a check that did not run** (`KI`, CRITICAL): a finding that reports a check not run -- a spec that does not parse (1.0, 2.0, 2.8, 3.0, 5.0, 6.0), a block whose `slot_derivations` 2.8 cannot read, a cohort with no dbGaP index (3.0), and every Phase 5 missing input (no Visit block, the release check, a missing value-count, PHV or detail index, no `--cache-dir`) -- is never matched to an entry and never downgraded. An entry whose fingerprint matches one is itself a `KI` ERROR ("a did-not-run finding cannot be listed as a known issue"). Each component adds one `KI` CRITICAL per run listing every such finding ("N check(s) did not run: ..."), so the run fails at every `--fail-on` level, `critical` included. The real defects the same rules report (2.8 duplicate PHVs, a 3.0 `joins` or `slot_derivations` of the wrong type) are ordinary findings and can be listed;
- **a WARNING or HIGH of a rule outside the component's checks** (`KI`): a finding whose rule is not in the `checks` set the component passes to `finalize` has no baseline row in scope, so the ratchet would never hold it. It is an ERROR naming the rule ("rule X reported a finding but is not in this component's checks set").

Fingerprints are unique per run (two findings with one fingerprint get ` (#2)`), so an entry matches at most one finding; a duplicate entry is rejected when the file is read.

Two commands rewrite the files. Both run only under `run_all.py` and refuse a `--file` run, so a partial run never rewrites rows it did not see:

- `HVLINT_PRUNE=1 python hv-lint/run_all.py --cohort all` removes ONLY entries and baseline rows that match nothing, and never adds one. Every stale-entry and fixed-WARNING message prints it. After a PR that fixes known issues, this one command is the whole bookkeeping. It writes only from a clean run: each component stages what it would remove, and `run_all.py` writes nothing when any phase failed or was skipped (`--skip`), or any component's run has a check that did not run, an ERROR or CRITICAL with no fingerprint (a finding about a file that is not a cohort file, such as `hv-lint`), an ERROR not in `known_issues.yaml`, or a new WARNING. A partial fix that changes a finding's message, or a cohort whose checks did not run, would otherwise read as fixed; add the new entry or baseline row first, then prune. It also refuses any removed entry or row (above) unless `HVLINT_PRUNE_REMOVED=1` is set as well: `HVLINT_PRUNE=1 HVLINT_PRUNE_REMOVED=1 python hv-lint/run_all.py --cohort all` prunes them, lists each one, with its file and block, in the run summary, and appends each to `hv-lint/baselines/removed.yaml` (rule, file, block, message, issue, date, why), so the PR diff names every removal; CI lists the lines a PR adds there in its job summary. The prune reports the number of entries it actually deleted. A staged entry it cannot find on a line of its own refuses the prune ("Prune REFUSED, nothing written") instead of reporting a count the file does not show.
- `HVLINT_UPDATE_BASELINE=1 python hv-lint/run_all.py --cohort all` rewrites the WARNING baseline from the run, so it can add rows as well as drop them: accepting a new WARNING is a reviewed diff of `warning_baseline.json`, one line per finding. It never adds a row for a rule whose finding is a lost, unlinked or invalid record (`NO_BASELINE_RULES`) -- 1.0 and 2.0 (a file with no blocks), 1.8 (a visit label the table's other blocks contradict), 2.4 (`<Class> has no slot_derivations`: the block derives no slots, so it emits an empty or invalid record), 3.9 and 3.15 (observed codes dropped, a declared code never mapped), 5.2 (a visit label no Visit block defines), 5.12 (an id expression the visit checks cannot read). For those it reports an ERROR and prints the `known_issues.yaml` line to add instead, so accepting one names the issue that tracks it. The rows of those rules already in the baseline stay until their migration (#885 gate v2). Like the prune, it is staged: the phases rewrite a copy, and `run_all.py` replaces the baseline with it only when every phase ran and passed ("Baseline update REFUSED, nothing written" otherwise, including any `--skip`). Each phase rewrites only the rows in its own scope, so a failed or skipped phase would otherwise leave a baseline derived from part of the run. It also writes nothing from a run with a check that did not run or an ERROR/CRITICAL with no fingerprint. A stale known-issue entry is reported as an INFO in an update run, not an ERROR: the update never touches `known_issues.yaml`, and failing it would deadlock a PR that fixes an entry and adds a WARNING (the prune refuses the new WARNING). The next check run fails on the entry until the prune removes it. It always keeps a removed file's or block's row, and lists each one it kept as an INFO: only the prune drops removed data, and it logs each removal to `removed.yaml`. Both rewriting modes refuse `--fail-on critical` (exit 2 before any phase runs): the gate is the phase exit codes, and above `error` a stale entry or an unlisted ERROR would not fail its phase. With both variables set, run_all.py exits 2 before any phase runs and writes nothing (a component run under it reports a KI ERROR instead).

A `--file` run checks only that file's entries and rows. The two files are the record of what is known: their counts per rule, status and issue are read from the files, not quoted here, and with the files as committed every phase passes. Every `defect` and `pending` entry cites an open issue. Removing any one entry fails CI on exactly that finding.

### A8: Duplicate Detection Identity

Rules 1.2 (within a file) and 1.12 (across files) share one identity, `check_cross_file_duplicates.block_identities`:

`(class, populated_from table, source, concept, associated_visit, value_mappings, concept value_mappings, filter)`

where the source and mappings come from `condition_status` / `exposure_status` / `procedure_status`, or, for an observation (Observation, MeasurementObservation, SdohObservation), from its first value slot: the nested Quantity's `value_decimal` / `value_integer` / `value_concept`, else its own `value_enum` / `value_boolean` / `value_string`. When an observation sets a second value slot, that slot's source and mappings join the mappings part of the identity, so two blocks that differ there are not merged. The concept and its own `value_mappings` come from `condition_concept` / `drug_concept` / `procedure_concept` / `observation_type`.

A slot's source is the one linkml-map evaluates: `_derivations.winning_source`, the single precedence table (`_derivations.SOURCE_KEYS`) that rules 1.11 / 1.13 and the visit-id enumerator also read (`value` when not None, `unit_conversion`, `pivot_operation`, `expr`, `populated_from`, `sources`, `class_derivations` / `object_derivations`, each when truthy). A `populated_from` under an `expr` is dead (rule 1.13) and is not compared. A `unit_conversion` source carries the `populated_from` column it converts and its target, so the same column converted to two different units is two identities. A structured source (`sources`, `class_derivations`) is compared as canonical JSON. `value_mappings` count only when `populated_from` wins, since under any other source they are never applied (rule 1.11). The concept slot's `value_mappings` are part of the identity because two blocks that read the same concept variable but map it to different concepts emit different records.

The filter is the class's `filter_rows` in a normalized form (`filter_sig`): the expression is parsed (`_expr.parse`) and the constants of an `in` / `not in` collection are sorted (`in ['1', '0']` equals `in ['0', '1']`), because membership does not depend on order. Nothing else is rewritten. A cast is part of the filter: `str({p}) == '1'` and `{p} == '1'` are different filters, because a cast changes what linkml-map compares (a float-typed column reads `1.0`, so the first never holds where the second does), and `int({p}) in ['1', '2']` never holds while `{p} in ['1', '2']` can. Two filters that both cast and differ only in list order (`str({p}) in ['0', '1']`, `str({p}) in ['1', '0']`) still match. The tree is then dumped with `ast.dump`. A filter that does not parse is compared verbatim. Two filters that admit different rows (`{p} == 1`, `{p} == 2`) or a filter against no filter are different identities, so the blocks are not duplicates.

Other classes (MeasurementObservationSet, Visit, Demography, ...) are identified by their whole body, and so is a block of a status / observation class whose status or value slot is missing or has no source (no recognisable value slot, an empty `value`, or only the implicit same-name column): such a block is never skipped, and only an exact copy matches it. Context slots (provenance, ages, method_type) are not part of the identity: two blocks that differ only there still emit the same records twice.

A top-level `class_derivations` is read in every form linkml-map loads -- a mapping `{Condition: {...}}`, or a list whose items are `- Condition: {...}` or `- name: Condition` (`_derivations.iter_class_derivations`) -- by 1.2, 1.12 and every other Phase 1 block reader (1.6, 1.7, 1.8, 1.14). A list may name one class twice; the "differs only in" detail compares each occurrence with its counterpart. A slot whose `object_derivations` holds a list-form inner `class_derivations` is walked like any other nested class.

### A9: Severity Levels and Exit Code Behavior

| Severity | Meaning | Default exit behavior |
|----------|---------|----------------------|
| `CRITICAL` | Silently broken transform -- key ignored by pipeline | Fails |
| `ERROR` | Wrong data in output (typo, bad reference) | Fails (default `--fail-on`) |
| `HIGH` | Likely wrong but may be intentional (CURIE format) | Does not fail by itself; ratcheted like WARNING, so a new one fails |
| `WARNING` | Suspicious, needs human review | Does not fail |
| `INFO` | Advisory, expected patterns | Does not fail |

The `--fail-on` flag controls the threshold. CI runs every phase at `--fail-on error`; known findings are listed in `hv-lint/baselines/known_issues.yaml` (A7), and every WARNING and HIGH fingerprint is ratcheted against `hv-lint/baselines/warning_baseline.json`.

### A10: CURIE Validation Does Not Check Ontology Existence

Check 2.6 validates the **format** of CURIEs but does **not** verify the code actually exists in its ontology. For example, `OMOP:12345678` passes format validation but may not be a real OMOP concept. Ontology existence checking requires expert review.

`MeasurementObservation.body_site` is not validated at all. 382 blocks across 10 cohorts write free text there ("Right arm", "Abdomen", "Hip"), while BDC-HM gives the slot range `BodySite`, whose `site` is `AnatomicSiteEnum` (any UBERON term under anatomic site) with laterality as a `qualifier`. No rule checks it until a controlled vocabulary and a spec pattern for `BodySite` are agreed (owner decision 2026-12-16).

### A11: Study Folders and Cohort Detection

A study's specs live in one **study folder** directly under `priority_variables_transform/`, named in one of two forms. Each has a **token**, the name every `--cohort` value, finding and fingerprint uses for it:

| Folder | Token | Declared release |
|---|---|---|
| `ARIC-ingest/` (by cohort) | `ARIC` | `current_version` in `_manifest-aric.yaml` |
| `phs001119.v1/` (by dbGaP release: accession and study version, nothing else) | `phs001119.v1` | the folder name |

`_paths.study_token` is the one recogniser (`ARIC-ingest` -> `ARIC`, `phs001119.v1` -> `phs001119.v1`, anything else -> none) and `_paths.study_dir_name` its inverse. Discovery (`--cohort all`), a file's cohort, every folder a phase joins onto a path, the known-issue fingerprint (A7), CI's Detect step (`changed_cohorts.py`) and the root YAML gates (`validate_ingest_yamls.py`, `check_phv_dedup.py`, which find their files with `_paths.spec_files`) all go through it, so a folder one of them finds is a folder all of them find. `phs001119.v1-ingest/` is not a study folder: an accession token has one folder name.

A directory under `priority_variables_transform/` that holds YAML but is neither form -- `phs001119.v1.p1/`, `PHS001119.v1/`, `SPIROMICS/` -- is in no cohort, so no phase would read it. Phase 1 fails on it whatever `--cohort` names ("NO PHASE CHECKS IT"), and so does `validate_ingest_yamls.py`. `_`- and `.`-prefixed directories are exempt, and a study folder inside one (`_archive/ARIC-ingest/`) is not read: dm-bip never hands it to linkml-map, so `_paths.spec_files` skips it, as CI's Detect step does. A `_`-prefixed directory inside a study folder is read.

A file's cohort is the token of the outermost study folder of its path (`_paths.cohort_of_path`), counting only the transform directory's own name and the parts below it, so a file in a subdirectory of a study folder belongs to that cohort -- even a subdirectory itself named like a study folder (`ARIC-ingest/phs001119.v1/x.yaml` is ARIC's, because dm-bip hands linkml-map `ARIC-ingest/` and linkml-map reads it recursively, and CI's Detect step selects ARIC for it) -- and a checkout that itself sits under a directory named like a study folder does not put every file in that "cohort". Rules 1.12, 1.14, 2.8 and 2.15 and the known-issue fingerprint (A7) all read it this way.

`hv-lint/_cohorts.py` resolves every `--cohort` token the same way in every phase:

- The canonical name is the study folder's token, matched case-insensitively and through `_cohorts.ALIASES`, so `copdgene` resolves to `COPDGene`, `HCHS-SOL`, `hchs_sol` and `hchs` resolve to `HCHS`, and `PHS001119.V1` resolves to `phs001119.v1`.
- `--cohort all` means every study folder; there is no hard-coded cohort list.
- The cache key is the cohort's declared release (see the dbGaP Cache Architecture above). `HCHS` finds its declaration in `_manifest-hchs_sol.yaml` through the same alias table. A `phs######.v#` folder declares itself and its only cache key is that release (`_cohorts.candidate_keys`): with no artifact for it, the phases fail closed as for any missing index. The fetch manifest's `current_version` governs only `<COHORT>-ingest/` folders.
- Rules keyed by cohort name -- 1.8's table-name arm (`TABLE_NAME_COHORTS`), 1.14 (`VISIT_EVIDENCE`), the sub-phase map of 1.8 and 5.8 (`_visit_ids.SUB_PHASES_BY_COHORT`) -- read their table through `_cohorts.for_cohort`, which resolves an accession token to its cohort by the fetch manifest with that `study_id`, version ignored (`phs000179.v7` -> `copdgene` -> `COPDGene`'s entry), else by `dbgap-cache/manifest.json`'s `cohort` for that release. An accession no manifest names matches no cohort-keyed rule.
- A named cohort with no study folder and no cache fails Phases 1, 3 and 5 rather than passing with nothing checked.

Two folders of one study are two cohorts to every rule, each linted against its own release: `ARIC-ingest/` against the v8 `_manifest-aric.yaml` declares, `phs000280.v9/` beside it against v9, so a migration can carry both. Cross-file rules (1.12, 2.8) compare files within a folder, not across the two.

### A12: The Lint Job's Dependencies Are Locked with Hashes

Both CI jobs, `hv-lint` and `unit-tests`, install `pip install --require-hashes -r hv-lint/requirements-lint.txt`. The lock is compiled from `hv-lint/requirements-lint.in`, which pins the direct dependencies -- `pyyaml`, `yamllint`, `linkml-runtime`, `linkml-map`, and the unit tests' `pytest`; that file is the only place their versions are written -- and every transitive one is pinned with its sha256 (`linkml-map` brings in the full `linkml` toolchain). Phase 2 is enforced and every WARNING and HIGH is ratcheted, so, as with `BDCHM_REF` (A1), a new release of yamllint, linkml-runtime (whose SchemaView slot induction feeds 2.4 and 2.7) or PyYAML must not change findings under a PR that did not ask for it.

The lock is universal: `uv pip compile hv-lint/requirements-lint.in --universal --python-version 3.12 --generate-hashes -o hv-lint/requirements-lint.txt`. Platform-only packages carry an environment marker (`colorama ; sys_platform == 'win32'`, which click and pytest need on Windows), so the same `--require-hashes` install works on the Linux runner and on Windows; every version is the one the linux-only lock pinned. To bump a dependency: change its pin in the `.in` file, recompile, run `HVLINT_UPDATE_BASELINE=1 python hv-lint/run_all.py --cohort all` in the new environment, and review the lock, known-issue and baseline changes in one PR. The unit-test job installs the same lock, so the end-to-end tests that need linkml-runtime and linkml-map (Phase 2's main) run in CI instead of skipping.

---

## Phase 1: YAML Structural & Formatting

**Scripts**: `hv-lint/phase-1/validate_yaml_structure.py` (checks 1.1-1.5, 1.7, 1.9, 1.10, 1.11, 1.13, 1.15), `hv-lint/phase-1/run_yamllint.py`, `hv-lint/phase-1/check_quoting_rules.py`, `hv-lint/phase-1/check_cross_block_consistency.py` (1.6), `hv-lint/phase-1/check_cross_file_pht_consistency.py` (1.8, 1.14), `hv-lint/phase-1/check_cross_file_duplicates.py` (1.12)
**Dependencies**: PyYAML
**No schema or external data required** -- YAML files only.
**Files read**: the files linkml-map reads (`_paths.spec_files`, which mirrors linkml-map's `spec_merge.resolve_spec_paths`): every `*.yaml` and `*.yml` under each study folder (A11), recursively. The block rules (1.1, 1.2, 1.6, 1.7, 1.8, 1.11-1.15) read spec files only: they skip a `_`-prefixed settings-only file (`_ids.yaml`: `mint_ids` and `class_defaults`; `_paths.is_spec_file`), which has no `class_derivations`, and it is not counted in "Files checked". A `_`-prefixed file that does carry `class_derivations` is translated by linkml-map, so it is a spec and every block rule reads it; a `_`-prefixed file that does not parse is read as a settings file. yamllint, the quoting checks, the raw-text checks (1.3, 1.4, 1.5, 1.9, 1.10) and the 1.0 parse check read every YAML file, settings files included, so a settings file that does not parse is still a 1.0 finding. Rule 2.15 reads the settings.

### 1.1 Expression Syntax Validation

Validate all `expr` fields for syntactic correctness.

- **Checks**: Balanced Jinja delimiters (`{%`/`%}`, `{{`/`}}`), non-empty expressions, no empty variable references (`{{ }}`)
- **Severity**: ERROR for unbalanced/empty; WARNING for empty variable references

### 1.2 Duplicate Block Detection

Detect two blocks in one file that emit the same records, using rule 1.12's identity (assumption A8). The core message says "is identical to block N" when every class-level key, the filter included, is equal, and "emits the same records as block N" when a class-level key differs (a filter written differently included). What differs between the two copies -- the context slots, and any class-level key such as `filter_rows` (`filter_rows wording` when the filters differ only in writing), or "identical apart from `range:` annotations" -- is named in the `[example: ...]` suffix, which the known-issue fingerprint drops, so editing a context slot of either copy does not re-key the finding. A group of duplicates is reported on every member except the one with the smallest known-issue block identity, so swapping the blocks of a pair keeps its fingerprint.

- **Catches**: Copy-paste duplicates, blocks that would produce identical output records. Blood-pressure replicates and per-drug blocks that read different source variables are not duplicates.
- **Severity**: ERROR

### 1.3 Inline Comment Detection

Inline comments -- trailing `# ...` appended to active YAML code lines -- must be detected. Standalone comment lines (entire lines starting with `#`) are not affected.

- **Severity**: ERROR
- **Rationale**: REVIEW/TODO notes should be tracked in GitHub Issues, not embedded in YAML.

### 1.6 Cross-Block Slot Consistency

Detect slots present in one `class_derivation` block but missing from another block of the same BDCHM class within the same YAML file.

- **Excluded slots**: `id`, `associated_participant`, `associated_visit` (legitimately vary between blocks), and the descriptor / provenance slots `associated_evidence`, `method_type`, `range_high`
- **Severity**: INFO (no compared slot is required; 260 of 286 findings on main were legitimate differences)

### 1.7 Semantic Duplicate DrugExposure Blocks

Detect DrugExposure blocks within a file that share the same source PHV(s) in `drug_concept` but map to different vocabulary codes (e.g., one ATC, one VANDF).

- **Reported on** the group's block with the smallest known-issue identity, as 1.2 is, so swapping the blocks does not re-key its baseline row.
- **Severity**: WARNING

### 1.8 Cross-File PHT Visit Label Consistency

Each data block's `associated_visit` is read as a label SET by the shared enumerator (`hv-lint/_visit_ids.py`): every case() arm is enumerated, comparison operands (`'P2'`, CARDIA `'HBP'`) are never labels, and a `(True, ...)` fallback arm (`FHS UNKNOWN VISIT`) is dropped. Blocks are grouped by PHT.

- **ERROR** (table-name cohorts only): a block with exactly one label disagrees with the exam its table encodes in its dbGaP short name (`ex<cohort>_<exam>s`, `..._ex<NN>_<cohort>[b]_...`; a description range such as "Original Cohort Exams 1 - 7" widens it; derived `vr_` tables encode no single exam). The arm judges only blocks of a cohort in `TABLE_NAME_COHORTS` (FHS today): another study's table that happens to be named `ex1_5s` encodes nothing about its visits and gets no finding. The short names and descriptions come from `<release>_tables.json.gz` (`build_phv_stats_index.py --tables`). A cohort in `TABLE_NAME_COHORTS` needs that index: when it is absent the run fails ("1.8's table-name check DID NOT RUN"), because without the names this arm judges nothing and the run would otherwise pass.
- **ERROR** (any cohort): a block with exactly one label disagrees with a label that at least 2 other single-label blocks of the same table carry, and those are at least 80% of the table's other single-label blocks -- a copy-paste label on a single-exam table (the #782 class). The largest share of disagreeing blocks any single-label block faces is 28% (ARIC pht012853, a wide multi-exam table), well under the threshold. Relabelling MESA hdl b1 `MESA CLASSIC EXAM 2` among 118 EXAM 1 blocks fails Phase 1, and so does relabelling MESA cac_volume b42 `MESA CLASSIC EXAM 4` on pht001205, whose other 3 blocks are `MESA AORTIC CT EXAM 4`.
- **WARNING**: two blocks of one table carry label sets that overlap while neither contains the other, unless BOTH blocks are justified by dbGaP. A block is justified when every one of its value variables has a parseable `Collected in: P1 P2` interval `c`, a variable read only in `filter_rows` not counting as one (it selects the block's rows; its own interval says nothing about the labels, so COPDGene's P1/P2 history blocks filtering on `phase_study`, collected P1 P2 P3, are judged by their value variables alone), and its label phases `ph` (the last token of each label) satisfy `c ⊆ ph ⊆ expand(c)`: every phase the variable was collected at is labelled, and every labelled phase was collected, directly or as a sub-phase the cohort declares (`_visit_ids.SUB_PHASES_BY_COHORT`; COPDGene P3B under P3). Two blocks that each label exactly the phases their own variables were collected at overlap by design (COPDGene asthma `{P1, P2}`, collected P1 P2, beside afib `{P2, P3, P3B}`, collected P2 P3). A block that omits a collected phase, labels a phase its variable was not collected at, has a value variable with no parseable interval, or has a label with no phase token is not justified, and the pair still WARNs. The intervals are read from the detail index only for cohorts with an overlap to judge; when that index is absent nothing is justified, so every overlap WARNs. The cohorts whose intervals are loaded are the ones `overlap_cohorts` names; `tests/test_phase1_discovery_and_identity.py` drives `main()` on a tree with a justified overlap and fails if that set is emptied. The finding names the other label set's block with the smallest known-issue identity, not the first one scanned, so adding a file that sorts earlier or reordering the file list does not re-key a row.
- Not reported: a block whose label set is a superset of another's (MESA potassium b0's Exam 3/4 case beside Exam 4 blocks), different single exams of one multi-exam table (no label holds 80%), or an overlap justified on both sides by collection intervals (COPDGene pht002239's phase-subset pairs).
- **Excluded**: Visit class blocks (they define visits, not consume them)

### 1.9 Common Typo Detection

Detect known misspellings in YAML file text that silently produce wrong slot names or values.

- **Known typos**: `expsoure_provenance` -> `exposure_provenance`, `expsoure` -> `exposure`, `vetricular` -> `ventricular`, `diagnoisis` -> `diagnosis`, `observaton` -> `observation`, `measurment` -> `measurement`, `particpant` -> `participant`, `assocated` -> `associated`
- **Severity**: ERROR

### 1.10 Space-in-Key Detection

Detect YAML keys with illegal internal spaces (e.g., `populated from:` instead of `populated_from:`). These are silently accepted by YAML parsers but create wrong keys the pipeline ignores, causing silent data loss.

- **Patterns**: `populated from`, `slot derivations`, `class derivations`, `value mappings`, `object derivations`, `unit conversion`, `source unit`
- **Severity**: CRITICAL -- key is silently ignored, data loss

### 1.11 A Modifier or Derivation linkml-map Never Applies

One table-driven check with 1.13 (`validate_yaml_structure.check_dead_slot_keys`), over every slot derivation at every depth (`_derivations.walk_slot_derivations`). linkml-map (`ObjectTransformer._derive_slot`) evaluates exactly one source per slot, the first that is set in the order `value` (not None), `unit_conversion`, `pivot_operation`, `expr`, `populated_from`, `sources`, `class_derivations` / `object_derivations` (each truthy), else the source column of the slot's own name. The modifiers `value_mappings`, `expression_mappings`, `missing_values`, `value_if_missing`, `value_if_unmapped` and `offset` are applied only on the `populated_from` branch; `missing_values` is also applied on the implicit same-name branch.

1.11 reports each modifier that is set but never applied: `value_mappings` beside `expr` (#701: CARDIA Year 15 income emitted raw codes 1-11), beside `value` or `unit_conversion`, a `missing_values` or `value_if_missing` beside `expr`, or `value_mappings` on a slot with no source at all. The raw source value is emitted unmapped, un-nulled or unfilled.

1.11 also reports a slot that sets both `class_derivations` and the deprecated `object_derivations` (both non-empty):

- On a slot of a top-level class, linkml-map's spec scan (`spec_scan`, run by `spec_normalizer.normalize_spec`) rejects the spec with `SpecificationError`, so nothing the spec holds is translated. Message: `class_derivations and object_derivations both set on <path> -- linkml-map refuses to load the spec: SpecificationError`.
- On a slot of a nested class derivation, the scan does not look. The spec loads, and `_flatten_object_derivations` overwrites the slot's `class_derivations` with the flattened `object_derivations`, so the `class_derivations` never run. Message: `class_derivations and object_derivations both set on <path> -- linkml-map replaces the class_derivations with the object_derivations, so the class_derivations never run`.
- Either key alone, or one of them empty, is not reported.

- **Fix**: replace the winning source with `populated_from` when the modifier carries the meaning; delete the dead modifier when the winning source already returns final values. For the derivation pair, move the `object_derivations` content into the list-based `class_derivations` and delete `object_derivations`.
- **Message**: names the winning source and the dead key; `expr and value_mappings both set on <path> -- linkml-map evaluates the expr and silently ignores the mappings` for the #701 case.
- **Severity**: CRITICAL -- a modifier silently ignored (same class as 1.10), a spec that does not load, or a derivation silently replaced
- **Not reported**: a modifier on the `populated_from` branch; `missing_values` on a slot with no source key. A key whose value is unset by linkml-map's own test (`value: null`, an empty `expr`, an empty mapping) is not a source and not a dead key.
- On the #894 specs 1.11 reports nothing.

### 1.12 Cross-File Identical Blocks

Detect blocks in different files of the same cohort that emit the same record: identical on class, `populated_from` table, source (the status / value slot's source as linkml-map evaluates it, `winning_source` -- A8), concept (`drug_concept`, `condition_concept`, `procedure_concept` or `observation_type`), `associated_visit`, the status / value slot's `value_mappings`, the concept slot's own `value_mappings`, and the class's `filter_rows` in normalized form (A8), so two blocks whose filters admit the same rows but list the codes in a different order are still the same record, and two blocks with genuinely different filters are not. Covers every class, DrugExposure included (#879; 13 identical DrugExposure pairs were removed by hand in #833).

- **Not compared**: provenance, evidence, age and other context slots -- two blocks that differ only there still emit the same fact twice. The finding opens "Identical to <file> block N" only when every class-level key, the filter included, is equal; otherwise it opens "Same records as <file> block N". What differs -- context slots, and class-level keys other than `slot_derivations` (`filter_rows wording` when the filters differ only in writing, `filter_rows` otherwise), or "identical apart from `range:` annotations" -- is in the `[example: ...]` suffix, outside the known-issue fingerprint: editing `associated_evidence` or a provenance slot of one copy keeps the finding's entry.
- **Cohort**: a file's cohort is the outermost study folder below the transform directory (A11), so a file in a subdirectory of a study folder is compared with the rest of its cohort.
- **Classes without a status / value slot** (Visit, Person, Demography, ...), and status / observation blocks with no recognisable value slot or no source on it: compared on the whole block body, so only exact copies match. An observation's top-level `value_boolean` / `value_string` / `value_enum` is a value slot (A8).
- **Within one file**: left to 1.2.
- **Known issues**: `hv-lint/baselines/known_issues.yaml` (assumption A7): the 44 FHS `med_use.yaml` / `tak_*` / `hypert_trt.yaml` pairs (#901, the FHS cohort review; D12 keeps the `tak_*` / `hypert_trt.yaml` copy and deletes the `med_use.yaml` one, PR #903) and the 12 Condition pairs held with #899 (D94 option A; first listed in #881 section 2).
- **Severity**: ERROR

### 1.13 A Source Key That Loses linkml-map's Precedence

The other half of 1.11's check: a source key that is set but loses to an earlier one in the order above, so linkml-map never reads it.

- **INFO**: a dead `populated_from` (beside `expr` or `value`). It reads as the source but nothing is read from it. On main every one is a CARDIA `Quantity.value_decimal` beside an `expr` (albumin_urine, bdy_hgt, creat_urin, insulin_blood), all behaving as intended; their message is `populated_from and expr both set on <path> -- linkml-map evaluates the expr and ignores populated_from`.
- **WARNING**: any other dead source -- an `expr` under a `value`, a `class_derivations` under a `populated_from`, an `expr` under a `unit_conversion`, ... A computation the author wrote never runs.
- **Not dead**: a `populated_from` beside `unit_conversion`: `perform_unit_conversion` (`linkml_map/functions/unit_conversion.py`) reads the slot's `populated_from` as its input column. `class_derivations` beside the deprecated `object_derivations` is not a 1.13 finding: the pair is a 1.11 CRITICAL (the spec does not load, or the `object_derivations` replace the `class_derivations`).
- **Drift guard**: `tests/test_phase1_identity_and_dead_keys.py` reads the installed linkml-map's `_derive_slot` dispatch chain and `perform_unit_conversion`, and fails when either no longer matches `_derivations.SOURCE_KEYS` and the unit_conversion exception. `tests/test_phase1_list_forms_and_fingerprints.py` pins that Phase 1 holds no copy of the table.

### 1.14 Visit Label vs dbGaP Exam

A block with exactly one visit label whose own dbGaP metadata names a different exam. 1.8's majority arm needs at least two other blocks on the table, so a table with one block (ARIC ATRFIB31, ATRFIB41, TIAD04, TIAE04) is caught only here.

- **ARIC**: the bracketed source of a value variable's description (`[Atrial Fibrillation. ATRFIB41. Visit 4]`, `[TIA/Stroke Form, Cohort Visit 4]`) against an `ARIC EXAM N` label. A number outside the brackets ("since visit 1") is not the variable's visit.
- **MESA**: the table's dbGaP short name (`MESA_Exam4Main`, `MESA_AncilMesaLungExam3CT`, from `phs000209.v13_tables.json.gz`) against a `MESA ... EXAM N` label.
- **Not judged**: a label with no exam number (`ARIC CHEM 2`, `MESA LUNG CT`), metadata naming none, a block with several labels. A block whose value variables name several visits passes under any of them.
- **Measured**: on main c0307803 it judges 673 of ARIC's 977 and 554 of MESA's 853 single-label blocks and reports 3, the ARIC labels confirmed wrong in review (afib ATRFIB41 `EXAM 3`, stroke TIAD04 and TIAE04 `EXAM 1`; listed under #872, fixed by #888). On main 2a28934a, after #888 and #889, it judges 673 of ARIC's 970 and 553 of MESA's 852 single-label blocks (297 and 299 name no exam) and reports none.
- **Data**: a missing detail index (ARIC) or table-name index (MESA) fails the run.
- **Cohort**: a file's cohort is the outermost study folder below the transform directory (A11); a checkout that itself sits under a directory named like one does not change it.
- **Not applicable**: a cohort with no visit-evidence pattern (every cohort but ARIC and MESA) gets one INFO finding, "1.14 not applicable: no visit-evidence pattern for cohort <X>", so a 1.14 pass is not read as coverage. INFO is not ratcheted, so the notice never enters `warning_baseline.json`.
- **Severity**: ERROR

### 1.15 value_mappings Key Is Not a String

A `value_mappings` key whose parsed YAML type is not `str` -- bare `0:` (int), `Yes:` / `No:` (bool), `~:` (None), `1.5:` (float) -- at any nesting depth. linkml-map looks a source value up as `value_mappings.get(str(v))`, and its `SlotDerivation` model rejects a non-string key (both re-checked on the locked version), so the mapping never matches (or the spec does not load). The code rules (3.9, 3.15) stringify keys before comparing, so they cannot see it. On main 2a28934a + #885 no key is affected; the convention held by habit (gate review B7).

- **Severity**: ERROR

---

## Phase 2: BDC-HM Model Conformance

**Scripts**: `hv-lint/phase-2/validate_model_conformance.py` (checks 2.1-2.7, 2.5b, 2.10, 2.12, 2.14, 2.15), `hv-lint/phase-2/check_phv_dedup.py` (2.8)
**Dependencies**: PyYAML, linkml-runtime (for `SchemaView`), linkml-map (2.1's valid keys, A2; check 2.12, imported on first use; 2.15's minting settings when it imports)
**Data required**: YAML files + BDCHM LinkML schema (fetched at runtime or local) + linkml-map model constants
**Files read**: the files linkml-map reads for each cohort (`_paths.spec_files`): every `*.yaml` and `*.yml` under its study folder (A11), recursively. A settings-only file -- one whose name starts with `_` and that holds no `class_derivations` (`_ids.yaml`), or does not parse -- is not a spec: dm-bip merges it with every spec of its cohort, so 2.1-2.14 (2.8 included) do not lint it, and 2.15 reads it (an unparseable one is a 2.15 finding, and a 1.0 one). A `_` file that holds `class_derivations` is translated, so it is linted as a spec. Rule 2.15 reads the settings of every YAML file of the cohort, `.yml` included.

Every phase reads a block's top-level `class_derivations` in either form linkml-map loads: a mapping `{Class: {...}}`, or a list of `- Class: {...}` / `- name: Class` items (`_derivations.iter_class_derivations`). Every block reader of Phases 1, 2, 3 and 5 runs on both forms, as does the known-issue block identity (A7), which names a class the list holds twice twice (`Condition+Condition`). In Phase 2, rules 2.1 to 2.7, 2.8, 2.10, 2.12, 2.14 and 2.15 all run on both forms. A class body that is null (`Condition:` with nothing after it) loads as a class with no slots and is checked as one. A list item that is neither form, a list item whose class body is neither a mapping nor null (`- Quantity: pht000001`), and a mapping entry whose body is neither a mapping nor null are 2.5 ERRORs ("class_derivations item N is not a recognized derivation"; "<Class> class derivation body is str, expected a mapping: linkml-map fails to load the cohort"), so none is skipped silently; the other rules skip such an item. Rules 2.8 (the per-cohort PHV grouping) and 2.15 (the cohort whose `_ids.yaml` applies) find a file's cohort with `_paths.cohort_of_path` (A11).

### 2.0 File Not Checked

A spec file that does not parse (ERROR), a block that is not a mapping (ERROR), or an empty file (WARNING). Each is marked as a check that did not run (`_known_issues.mark_unrun`), so a known-issue entry cannot silence it. 2.0 is a lost-or-unlinked rule (`NO_BASELINE_RULES`): the baseline update never adds a row for one.

### 2.1 LinkML-Map Key Validation

Validate every key in every `class_derivation` and `slot_derivation` block against the `linkml_map.datamodel.transformer_model`.

- **Catches**: Invalid keys -- template rendering errors, hand-editing typos in structural keywords, any key not defined in the linkml-map model
- **Implementation**: Three frozen sets (`VALID_TRANSFORMATION_SPEC_KEYS`, `VALID_CLASS_DERIVATION_KEYS`, `VALID_SLOT_DERIVATION_KEYS`) checked at each nesting level. Object derivation items and nested `class_derivations` are recursively validated.
- **Severity**: CRITICAL

### 2.2 BDCHM Slot Name Validation

Validate every slot name inside `slot_derivations` against the valid slots for its parent BDCHM class.

- **Source of truth**: BDCHM LinkML schema -- `SchemaView.class_induced_slots()` per class (includes inherited slots)
- **Severity**: ERROR

### 2.3 BDCHM Class Name Validation

Validate every class name used as keys in `class_derivations` against the BDCHM schema.

- **Source of truth**: BDCHM LinkML schema -- `SchemaView.all_classes()`
- **Severity**: ERROR

### 2.4 Required/Recommended Slot Enforcement

Validate that each BDCHM class block includes its required and recommended context slots.

- **Source of truth**: BDCHM schema `required` and `recommended` annotations per class -- not a hardcoded list
- **Severity**: ERROR for a missing required slot; INFO for recommended.
- **Severity of `<Class> has no slot_derivations`**: WARNING, and the baseline update never accepts a new one (A7): the block emits an empty or invalid record, so accepting it is a `known_issues.yaml` entry naming its issue. This is the key being absent.
- **A `slot_derivations` that is present but not a mapping is an ERROR**, at any depth, and its required and recommended slots are then reported as missing:
  - `slot_derivations: null` (the key with nothing after it): linkml-map calls `.items()` on it while normalizing the spec, so no spec of the cohort loads. Fix: list the slots, or delete the key.
  - a list (`- slot_name: {...}` items): HV-Lint reads only the mapping form `slot_name: {...}`, so no rule checks any of those slots. Fix: write it as a mapping.
  - any other type ("slot_derivations is str, expected mapping").
- **A slot body that is neither a mapping nor null** (`condition_status: PRESENT`) is an ERROR ("slot derivation is str, expected a mapping: linkml-map fails to load the cohort"), and the slot is not checked further. A null slot body (`unit:` with nothing after it) loads as a slot with no source; it counts as present and is checked as `{}`, and 2.12 reports it on a required slot because it is always null.
- **A required slot that is present but can come out null is 2.12's, not 2.4's.** 2.4 checks presence only. Whether a `case()` with no `(True, ...)` arm, or a `(True, None)` catch-all, leaves the slot null depends on the block's `filter_rows`, which may admit only rows an arm maps; 2.12 evaluates the filter with the derivations and decides it.
- **`id` is 2.15's, not 2.4's**: it is required on every class, and it is either derived by the block or minted by linkml-map under the cohort's `_ids.yaml` settings. 2.15 checks that one of the two holds.
- The advisory `age_at_observation` INFO on MeasurementObservation is removed (#885): the slot is optional, every one of its 1,003 findings set `associated_visit`, and 64% of those visits carry an age.

### 2.5 Object Derivation Structure Validation

Validate that all `object_derivations` follow the correct structure:
1. Must be a list
2. Each item must be a dict
3. Each item must contain `class_derivations`
4. Keys validated against `VALID_TRANSFORMATION_SPEC_KEYS`
5. Nested `class_derivations` are recursively validated

A slot's own nested `class_derivations` may be a list (`- name: X` / `- X: {...}` items) or a mapping (`X: {...}`); linkml-map loads both, and both are checked (2.5b and the recursion included). Each of these is an ERROR:

- a nested `class_derivations` that is neither a list nor a mapping;
- a list item that is not a dict, or that is neither form: several keys and no `name`, or a single class whose body is neither a mapping nor null (the message names the keys, or the body's type);
- a mapping entry whose body is not a mapping. A null body is a load failure here, unlike at the top level: linkml-map rejects it in the slot-level mapping form ("class_derivations entry 'X' on ... is NoneType, expected a mapping: linkml-map fails to load the cohort").

The top-level forms are described under Phase 2 above.

- **Severity**: ERROR

### 2.5b Nested Class Range Validation

Validate that the class nested inside an `object_derivations` block, or in a slot's own nested `class_derivations` (list or mapping form), matches the schema-defined range for the parent slot.

- **Subclass handling**: Accepts the exact range class OR any subclass via `SchemaView.class_ancestors()`
- **Severity**: ERROR

### 2.6 CURIE Format Validation

Validate ontology reference values matching `PREFIX:IDENTIFIER` against per-prefix format rules. Applied to static `value` fields, quoted CURIEs in `expr` fields, and every string `value_mappings` target, at every nesting depth.

- **Scope**: only a slot whose BDC-HM range takes a CURIE -- a `uriorcurie`/`uri`/`curie` type, or an enum that is open (`reachable_from`, or inherits one) or whose values are CURIEs (`condition_concept`, `observation_type`, `unit`, `visit_category`, ...). A free-text `string` slot is not checked: `Questionnaire: self-report` in `associated_evidence` is text, not a malformed CURIE.

- **Known prefix rules**:

  | Prefix | Regex Pattern | Description |
  |--------|--------------|-------------|
  | `OMOP:` | `^\d{4,9}$` | Numeric, 4-9 digits |
  | `RxCUI:` | `^\d{3,8}$` | Numeric, 3-8 digits |
  | `OBA:` | `^(\d{7}\|VT\d{7})$` | 7 digits, or VT followed by 7 digits |
  | `MONDO:` | `^\d{7}$` | Exactly 7 digits |
  | `HP:` | `^\d{7}$` | Exactly 7 digits |
  | `NCIT:` | `^C\d+$` | C followed by digits |
  | `LOINC:` | `^\d+-\d$` | Digits-dash-digit |

- **Additional checks**: Extra whitespace in CURIE, space after colon, known-bad `OMOP:380035630` (common ethnicity typo)
- **Unknown prefix (ERROR)**: a prefix the pinned BDC-HM schema's `prefixes:` map does not declare, and that is not in `HV_EXTRA_PREFIXES` (the drug vocabularies of `drug_concept` -- ATC, RxCUI, NDFRT, VANDF, MeSH -- plus NCBITaxon, which the schema declares as lower-case `ncbitaxon`, and LOINC). `MOND:0005015` is an ERROR. On main 2a28934a + #885 no value has an undeclared prefix.
- **Severity**: HIGH for a format problem (see A10). HIGH does not fail at `--fail-on error`, but it is ratcheted like WARNING (A7): a HIGH fingerprint not in `warning_baseline.json` fails. The tree has no 2.6 HIGH finding, so none is baselined.

### 2.7 Enum / Value Set Membership

Checks the value linkml-map writes into an enum-typed slot against the permissible values of the **schema** slot's enum, because BDC-HM validates the record against the schema.

The value is the one linkml-map writes (`transformer._target_enum_index`, `utils/enum_index.py`):

- linkml-map resolves the value through the index of the spec's `range:` when the slot derivation sets one, else of the schema slot's range.
- A **closed** enum -- one with no `reachable_from`, `matches`, `concepts`, `include`, `minus` or `inherits` -- has an index. It turns a spelling into its key, in tiers: the key, then the `meaning` (compared as expanded URIs), then the `title`, then an alias. The first tier with a match decides. `relationship_to_participant: ONESELF` is written as `OMOP:45884467`. A spelling that matches two keys in its tier does not resolve, and strict mode raises.
- Any other range -- an open enum, or a type such as `string` -- has no index, and linkml-map writes the value unchanged.

The rule uses linkml-map's own `EnumIndex` when linkml-map imports. Where it cannot be imported (Python 3.14), a stand-in with the same contract applies: key, then meaning as written, then a title or alias that names exactly one key.

**When a value is valid**

- **A spec-level `range:` that names a closed enum** decides how the value resolves, whatever the schema slot's range is (an enum, a dynamic enum, or a type such as `string`). A value that enum's index does not resolve is an ERROR, because strict linkml-map raises.
  - If the schema slot's enum has static values, the resolved key must also be one of its keys.
  - If the schema slot is a string or a dynamic enum, any resolved key is valid.
- **A value resolved by the schema slot's own closed enum** must resolve. That enum's keys are then valid by construction.
- **A value written unchanged** has no `range:` override that is a closed enum, and the schema enum is not indexed. It must be a **key** of the schema slot's enum. A meaning, title or alias is written as that text, which is not a permissible value.
- Inherited and included permissible values count.
- A slot with no static enum to judge against is not checked: a schema `string` slot, or a dynamic (`reachable_from`) enum, with no closed-enum override.

**Messages**

- **Title or alias written unresolved.** When the schema enum is open and the value is the unique title or alias of one of its values, the message names the key to write. `BaseObservationValueEnum` (`value_enum`) only `inherits` its values, so `value_enum: 8TH_GRADE_OR_LESS` is reported as "linkml-map does not resolve titles on an inherits enum; write 'OMOP:1990362'".
- **Meaning written unresolved.** A meaning written unchanged is reported as "a meaning of <Enum> and not one of its keys; write '<key>'".
- **Spec-level `range:`.** The slot is named with its range, for example `Condition.condition_status (range OtherEnum)`. Three cases are ERRORs:
  - the value does not resolve in a closed override enum (strict linkml-map raises);
  - it resolves to a key that the schema enum (when static) does not have;
  - the override is open or not an enum, and the unchanged value is not a key of the schema enum.
- **Ambiguous spelling.** A spelling that matches two keys in one tier reports linkml-map's own message.
- **One finding per written spelling.** A slot derivation gets one finding per target spelling, however many source codes map to it: the finding is keyed by (block, slot, target spelling). The message names the rule, the slot, the target, why it is invalid and the key to write. The source codes, and any further form that writes the same spelling (`value_if_unmapped`, a case() arm), are listed in a trailing `[example: from source '1', '2'; also value_if_unmapped]`, which the known-issue fingerprint drops. Mapping another code to an already-reported target does not re-key the finding. Each block, and each class derivation within a block, still reports its own finding.

**Covers**

- `value:` static assignments;
- `value_mappings:` target values;
- the `value_if_missing:` / `value_if_unmapped:` fallbacks, which linkml-map writes into the slot like a mapping target;
- `expr:` results, read from the parse tree: element `[1]` of each case() arm, so a membership tuple such as `in ("1","2")` is never taken for a result; both branches of a conditional (`'A' if ... else 'B'`), recursively through nested conditionals, never its test; and a bare string constant (`expr: "'PRESENT'"`). A comparison operand is never a result.

All of these are ERROR. A case() arm that returns the string `'None'`, `'null'` or `''` writes that string, which strict linkml-map rejects, so it is checked like any other result. An arm that returns Python `None` writes nothing and is not checked.

**Does not check**

- a slot with no static enum and no closed-enum `range:` override;
- an expression result other than a string constant in one of the positions above (a computed string, a constant inside a function call or concatenation);
- the string `None` in `value`, a mapping target or a fallback, which is 2.14's and is reported once.

Where linkml-map cannot be imported, the stand-in index compares meanings as written, not as expanded URIs, so a full-URI spelling of a meaning is reported. This over-reports and never hides a finding.

The cross-file consistency extension is removed: every finding was a family-history file, where relatives are meant to differ.

### 2.8 PHV Deduplication

Flag any PHV accession that is mapped as a measured value in more than one harmonized variable block within the same cohort.

- **Reported on** the use with the smallest known-issue block identity, and the uses are listed by file and identity, not scan order, so reordering files or blocks does not re-key the finding.
- **Severity**: ERROR. A YAML file that does not parse is also an ERROR (the file was not checked), and so is a block whose `slot_derivations` 2.8 cannot read -- one in a form other than a mapping or null, at any depth it reads (the list form included; rule 2.4 names it) -- "block not checked: ...". Both are marked as checks that did not run (`_known_issues.mark_unrun`): a PHV the check cannot see is not a PHV that is unique. The root `check_phv_dedup.py` (`validate_ingest_yamls.yml`) reads the same files (`_paths.spec_files`: `*.yaml` and `*.yml`, a `_` file with derivations included) and compares a PHV only within its study folder (`_paths.cohort_of_path`, the outermost), so `ARIC-ingest/` (v8) and `phs000280.v9/` sharing a PHV is two releases, not a duplicate; it fails on a duplicate and on a file that does not parse; its `KNOWN_ISSUES` is empty, and an entry that no longer matches a duplicate fails it.
- **Coverage**: raw measured values (Quantity `value_*` with a bare `populated_from`, top level or inside a MeasurementObservationSet). A Condition counts only when `condition_status` has `populated_from` and no `value_mappings`, so in practice Conditions are not covered.
- **DrugExposure is not covered** (here or in the root `check_phv_dedup.py`): a medication PHV mapped to two different concepts is often deliberate (spironolactone as diuretic and aldosterone blocker; a class block beside a drug-name block -- 45 such PHVs on main, 2026-10-07), and the real medication defect, the same block in two files with the same concept, is invisible to a distinct-concept check. Rule 1.12 covers it.

### 2.10 Unconditional age_at_condition_start on Binary Conditions

Flag Condition blocks where `age_at_condition_start` is populated unconditionally but `condition_status` maps both PRESENT and ABSENT rows. ABSENT rows would incorrectly receive an age value. An age written `None if <test on the block's own status variable> else ...` is guarded when the test sends every ABSENT code to `None` and at least one PRESENT code to the age. The test is evaluated by the shared evaluator (`_expr.holds`, linkml-map's comparison semantics) with the status variable bound to each code, once with the column loaded as text and once as a number: the guard must hold under both, because which typing the loader picks is not known (`None if {status} in (1, 2) else ...` is not a guard on a text column). Within one typing:

- an ABSENT code the test certainly sends to the age is not guarded;
- an ABSENT code the test cannot decide (it reads another variable, or a form the evaluator does not read) is not guarded either: the age may reach those rows, and "cannot tell" never hides the finding;
- when every ABSENT code certainly gets `None` and some PRESENT code cannot be decided, the structural form decides (guarded).

A guard that points the wrong way (`None` on PRESENT), or one whose literal never equals the ABSENT code in linkml-map (`== '0.0'` against code `0`), is not guarded.

- **Severity**: WARNING

### 2.11 Condition Missing ABSENT in condition_status (not checked)

Removed. As written it recommended mapping a follow-up question's "No" to ABSENT, the defect 3.18 rejects, and every one of its 127 findings on main was a false positive. An observed code a block drops is rule 3.9's, which weighs it by rows and skips follow-up questions.

### 2.12 Required Slot That Can Come Out Null

Flag a block where a BDC-HM required slot can be null on a row the block emits. A block emits one record per source row that passes its `filter_rows`, so a required slot derived by `value_mappings`, or by a `case()` with no catch-all, turns a blank or unexpected answer into a record that fails validation.

Nested objects are checked too, in every form a slot can hold them: `class_derivations` as a list or a mapping, and the `object_derivations` form (`_derivations.iter_nested_class_derivs`). A malformed container or item is 2.5's and is left out here. linkml-map drops a nested object whose slots are all null. One with some slot set and a required slot null (a CauseOfDeath with an `order` and no `cause`) is emitted and is invalid.

Each slot is evaluated from the source linkml-map reads: the first one set, in the order `value`, `unit_conversion`, `pivot_operation`, `expr`, `populated_from`, `sources`, then nested `class_derivations` / `object_derivations` (`_derivations.SOURCE_KEYS`). A slot that sets `value` and `expr` is the `value`. A slot that sets `expr` and `object_derivations` is the expression. A source the check does not model (`unit_conversion`, `pivot_operation`, `sources`) is not reported. A slot with no effective source -- a null body (`cause:` with nothing after it), `{}`, `value: null`, an empty `expr` or `populated_from`, or only modifiers -- is read by linkml-map from the implicit source column named like the slot; a dbGaP table's columns are phv accessions, never a BDC-HM slot name, so the slot is always null and a required one is reported. `missing_values` is read as linkml-map reads it (`_derivations.missing_values_of`): a scalar (`missing_values: 9`) is one code, never split into characters.

The check evaluates the block's `filter_rows` and derivations with linkml-map's own expression evaluator over invented source values: every literal the block compares a variable with, the numbers either side of a numeric literal, a blank, and stray values (`"Z"`, `99`). A block with more than 600 combinations is checked on a fixed sample, not exhaustively: each variable varied alone around two base rows, 600 pseudo-random rows, and then each of the first four sampled rows that passed `filter_rows` with every variable varied alone around it, so a narrow filter that the sample passes only by chance still has the rows next to it tried. It reports the slot with an example row. A variable used only inside `uuid5(...)` is treated as an id that is always present, and a joined table that supplies such an id is assumed to match; other joined tables are also tried with no matching row.

An expression that raises on a row is reported as well, because linkml-map reports a row error there: ERROR when it raises on a blank or on a value the spec itself names, WARNING when it raises only on a stray value. This covers every slot of the block's own class, required or not, since one raise fails the row. When a stray-only raise comes from a `float(...)` or `int(...)` cast, the message adds the fix: use linkml-map's null-safe arithmetic (`{x} * k`, or `0 + {a} + {b}`) and filter non-numeric rows. A block whose filter no invented row passes is reported as "not evaluated" (ERROR), so an unchecked block cannot pass the gate.

The example row in a message is an invented row chosen by search order, so it is written as a trailing `[example: e.g. ...]` that the known-issue fingerprint drops: editing a literal elsewhere in the block does not re-key the finding. The exception text (`ValueError: could not convert string to float: 'Z'`) stays in the fingerprint.

The check stops at the derived value. linkml-map then coerces it to the slot's datatype and applies `unit_conversion`, and either can raise on a stray value (text in a decimal slot). Those row errors are not modelled, so the WARNING count understates them.

Fix a null with a `filter_rows` that keeps only the rows that give a value, or with `value_if_missing` / `value_if_unmapped` when the row should still be emitted. For a nested object, derive its slots from the same condition so it is dropped whole.

- **Severity**: ERROR (null, a raise on a named value, or not evaluated); WARNING (a raise on a stray value). A WARNING is ratcheted (A7).
- **Requires linkml-map**: when it cannot be imported, 2.12 does not run. It reports one ERROR saying so, marked as a check that did not run (no known-issue entry can silence it), and 2.12 is left out of the run's scope, so its known-issue entries and baseline rows are neither matched, reported stale nor pruned.
- **Numbering**: 2.12 is this check (#977); the bare-None check is 2.14; 2.13 is reserved for range value validation (Backlog).

### 2.14 Bare None as a Written Value

The string `None` where linkml-map writes it into the record, in any slot at any depth:

- a `value_mappings` target (`'0': None`);
- `value: None`;
- `value_if_missing: None`;
- `value_if_unmapped: None`;
- a `case()` arm that returns the string `'None'`, on a slot that rule 2.7 does not judge (a `string` slot, or a dynamic enum with no closed-enum `range:`). Where 2.7 judges the slot, it reports that arm as a non-member, so 2.14 does not report it again.

YAML reads `None`, bare or quoted, as the string "None". linkml-map writes that string into the record from each of these keys (`"value_enum": "None"`, `"condition_severity": "None"`). YAML null (`null`, `~`) and an unquoted `None` in a case() arm write no string and are not reported.

**How to fix it**

- **A mapping target.** Map the code to the value it means. Delete the entry only when the code means missing, because an unmapped code emits null (#736, #883 item 9). Deleting a code that carries meaning is a real loss, and 3.9 then reports it. On a severity slot, a none / normal / present answer carries no grade and is not reported (WHI lvh_ekg b1 TTELVH `'4'` "None", `'5'` "Present").
- **A fallback.** Write the value the missing or unmapped answer means, or delete the key so the slot emits null.
- **A `value:`.** Write the value the slot means, or delete the slot derivation.
- **A case() arm.** Return `None` unquoted so the arm emits null.

Rule 2.7 skips the string `None` in the four keys, and 2.14 skips a case() arm on a slot that 2.7 judges, so each defect is reported once.

- **Severity**: ERROR

### 2.15 Identifier Neither Derived Nor Minted

linkml-map gives a record of a class with an identifier slot (`identifier: true` in BDC-HM, induced; none for an abstract or mixin class) the id its class derivation derives, or, when the derivation does not derive it, a content-hash id if minting is on (`transformer/content_id.py`). When neither holds, `map-data` refuses the entity before writing anything (`cli._require_identifiers`, over every class derivation of the entity, nested ones included): that class produces **no records** for the cohort.

Minting is decided as linkml-map decides it (`content_id.mints_ids`): the class derivation's own `mint_ids`, else its target class's entry in `class_defaults`, else the specification's `mint_ids`, else off. dm-bip maps a cohort with `linkml-map map-data -T <study folder>/`, which merges every YAML file under that directory into one specification (`utils/spec_merge.merge_spec_dicts`): `mint_ids` is the first one set and fragments must agree, `class_defaults` is the union by class name. The cohort's `_ids.yaml` holds those settings (`mint_ids: true`, with `Participant`, `Person`, `Visit` and `ResearchStudy` set to false because they derive their ids). 2.15 reads the settings from every file of the cohort the same way, using linkml-map's own functions when it imports.

- **ERROR, per class derivation (any depth)**: the target class's identifier slot is not derived and minting is off for it. The message says which setting decided it. A derivation's own boolean `mint_ids` decides alone: it outranks `class_defaults` and the specification's setting, so it is judged even when the cohort's settings could not be read. `mint_ids: true` is clean. `mint_ids: false` is an ERROR whose fix is to derive the identifier or set the derivation's own `mint_ids` true; changing `_ids.yaml` cannot override it.
- **ERROR, per cohort**: the cohort has no `_ids.yaml`, and some class derivation neither derives its identifier nor mints one by its own `mint_ids` or a spec block's. A cohort whose specs mint for themselves needs no `_ids.yaml`. A derivation whose own `mint_ids` is not a boolean, or one with no own setting in a cohort whose settings could not be read, counts as not minting, so the ERROR stands.
- **ERROR, per cohort**: `_ids.yaml` (or any spec block) sets a `class_defaults` key that is not a BDC-HM class, a `mint_ids` that is not `true`/`false`, a `class_defaults` entry with a key other than `mint_ids`, or values that conflict across files. Per-block 2.15 is not judged on such a cohort, since the effective setting is unknown.
- **ERROR, per cohort, did not run**: a `_`-prefixed file of the cohort does not parse; dm-bip's merge would fail on it too.
- **Does not check**: class-derivation inheritance (`is_a` / `mixins` between derivations), which no HV spec uses; `--continue-on-error`, under which linkml-map emits the records without ids.
- On the #894 specs (BDC-HM v1.5.0, and again on v1.6.0 at the merge of main) 2.15 reports nothing: every cohort has `_ids.yaml`, and every class derivation (nested included) that relies on minting is minted.

---

## Phase 3: dbGaP Structure & Cross-Reference

**Scripts**: `hv-lint/phase-3/validate_dbgap_crossref.py` (checks 3.1-3.5), `hv-lint/phase-3/validate_semantic.py` (checks 3.9, 3.10, 3.12, 3.14-3.16, 3.19), `hv-lint/phase-3/check_value_semantic.py` (3.11), `hv-lint/phase-3/check_status_semantic.py` (3.17, 3.18)
**Dependencies**: PyYAML, gzip, json
**Data required**: YAML files + compressed indexes from `--cache-dir` (basic index for 3.1-3.5; extended detail index for 3.9-3.18; value-count index for 3.9, 3.15, 3.17b, 3.18 and 3.19)
**Files read**: every Phase 3 component lints the files `_paths.spec_files` returns: every `*.yaml` and `*.yml` under each study folder (A11), recursively, minus `_`-prefixed settings files that carry no `class_derivations` (`_ids.yaml`; rule 2.15 reads them, and Phase 1's text-format checks lint them). A `_`-prefixed file that carries `class_derivations` is a spec and is read; one that does not parse is a settings file, and rules 1.0 and 2.15 report it.

### 3.1 PHV/PHT Accession Format Validation

Validate all `phv` and `pht` references match dbGaP accession format (`phv` + 8 digits; `pht` + 6 digits).

- **Scope**: every class's `populated_from` and `filter_rows` at any depth, a top-level class's `joins`, and every slot's `populated_from`, `expr`, `value_mappings` and `expression_to_value_mappings` keys, `expression_mappings` values and both sides of `expression_to_expression_mappings`, at any depth.
- **Severity**: ERROR

Rules 3.1-3.5 read a reference wherever linkml-map evaluates one (`utils/expression_locations.py`): a slot's `populated_from` and `expr`, `expression_mappings` values, `expression_to_value_mappings` keys, both sides of `expression_to_expression_mappings`, and every class's `filter_rows` at any depth (a nested class's filter included). A bare cross-table `{phv}` in `filter_rows` resolves to None, so the filter drops (or keeps) every row: 3.5 reports it like one in a slot.

### 3.2 PHT Existence

Flag any `populated_from: phtXXXXXX` that doesn't appear in the dbGaP index: the class table of every top-level class, and the `populated_from` table of every nested class derivation at any depth, which linkml-map joins on the subject ID ("PHT '<pht>' on nested <Class> (in <path>) not found in dbGaP variable index").

- **Severity**: ERROR

### 3.3 PHV Existence

For every PHV reference in every YAML file, verify it exists in the dbGaP variable index for that cohort.

- **Extraction scope**: the reference locations above -- `populated_from`, `expr` (regex search), `value_mappings` keys, `expression_to_value_mappings` keys, `expression_mappings` values, both sides of `expression_to_expression_mappings`, and `filter_rows` -- at every depth (nested `class_derivations` and `object_derivations`)
- **Severity**: ERROR

### 3.4 Qualified Reference Membership

A dotted `{pht.phv}` (or `populated_from: pht.phv`) must name the table the PHV is in; otherwise the synthesized join reads the wrong table. **Severity**: ERROR. A correct dotted reference produces no finding.

### 3.5 Cross-Table Reference Without a Join

A BARE `{phv}` or bare `populated_from`, in any slot or `filter_rows` at any depth, whose table is neither the table of the class it sits in nor of any class enclosing it -- each class's own `populated_from`, or the one it inherits when it has none (assumption A6). A declared join does not count: its column is None (`expr`) or None / a raise (`populated_from`). A nested class that re-joins a table already merged above it (outer A, middle B, inner A) makes every column of that table ambiguous, so a bare read of one is reported too. Write `{pht.phv}` to read any other table. **Severity**: ERROR.

### Phase 3: what a value_mappings key means

linkml-map matches a `value_mappings` key against the source value as an exact string, so a key is whatever the data holds: a code (`1`), its label written out (`Yes`, as JHS releases its data), or the code followed by its label (`1. Yes`). Rules 3.9, 3.11, 3.15, 3.17 and 3.18 read a key, and an observed value, through one resolver (`phase-3/_value_keys.py`, `resolve_key`). A key resolves, in this order, to:

1. the label of the declared code it equals;
2. the declared label it equals (whitespace collapsed), read with that label's code;
3. the declared label it spells after its code (`2. No`, `2 = No`, `2: No` for code `2` = "No"; `_labels.strip_code_prefix`). A key numbered `<code>. <text>`, `<code>) <text>`, `<code> = <text>` or `<code>: <text>` (whitespace after the separator, so `1.5` and `1:30` are not numbered) with a declared code is judged against that code's label (`numbered_agrees`, the AI pipeline's `answer_publication.numbered_answer` rule): it agrees when its text is a spelling of the label (case, punctuation and contractions ignored, or a content word in common: `2. Doctor's office` for "Doctor office", `1. Less than 1 hr a wk` for "Less than 1 hour a week"), and resolves to the code. It contradicts its code when its text is another code's label, shares no word but function words with its own (`1. No` or `1 = No` for code `1` = "Yes"; JHS SSFB19I publishes `1. Double vision` for 1 = "Yes"), or follows a code declared with an empty label (`9. Other` for 9 = "": the key says what the data dictionary does not): it then resolves to no code, as `via` "contradiction", with no answer kind, so no rule reads a polarity from it and 3.15 reports it. The prefix alone never decides what a key means. A range (`1-2 times`) is not a numbered value, nor is a `-` echo (`1 - No`);
4. its own text (`own_text`). The whole text is kept whenever `_labels.classify` reads it as an answer kind: `Yes - date unknown`, `No.`, `NO-MI`, `REFUSED - SCARED` and `Unknown-Yes` are read whole, because stripping their first word would change what they say. Otherwise a leading code echo is stripped only when the leading token is a number, a single character or one of the variable's declared codes (`3. Other` and `A) Other` read as "Other"). A declared code whose label is empty, written alone (`9`), also resolves here, keeping its code: the data dictionary does not say what it means. When the variable's observed values are known and the key is not one of them, it resolves to nothing: no row carries it, so there is no meaning to judge (3.15 reports it as a dead key).

Steps 1-3 with a non-empty label are "documented" (`KeyLabel.documented`: the data dictionary says what the key means); step 4 is not. The resolved label is classified by the shared `_labels.classify`. A study that spells its keys as labels (JHS) has its status keys judged like coded ones; a key that never occurs in the data is not read.

**Status slots.** A status slot is one whose range is the BDCHM status enum (PRESENT / ABSENT / HISTORICAL): `condition_status`, `exposure_status` and `procedure_status` (`_value_keys.STATUS_SLOTS`). It is decided by the range, never by a `_status` suffix: `vital_status` ranges over Alive / Dead, so it gets no status floor (3.9), no polarity check (3.17), no follow-up logic (3.9, 3.17, 3.18), and is judged by 3.11 like any other OMOP-valued slot. Phase 3 loads no schema, so the set is fixed; a new slot whose range is the status enum must be added to it.

### 3.9 value_mappings Completeness

Flags values the source holds that `value_mappings` drops (silent data loss), at every depth (nested `Quantity.value_concept` included). Each value is read the way linkml-map reads it: the enclosing `filter_rows`, then `missing_values`, then `value_mappings`, then `value_if_unmapped`.

- **Reference set**: the var_report's OBSERVED values (`<release>_stats.json.gz`). A declared code no row carries loses nothing. A key maps a value when it equals the code itself, the code's declared label, or the value exactly as the var_report observes it. Whatever spelling a study's data uses -- `2`, `No`, `2. No`, `2 = No`, `2: No` -- is matched when the var_report records that spelling, and only then: no spelling is synthesized, because linkml-map compares exact strings and a key the data does not hold never fires. Without var_report counts the declared codes are used, capped at WARNING, and only the code or its label maps a code: a key such as `C. $8,000 - 11,999` is not taken as the data's spelling of code `C` when nothing observed shows that spelling. With neither, INFO "could not be validated".
- **Labels**: an observed value means what `_value_keys.resolve_key` reads it as (its code's label, the declared label it spells, or its own text with any leading code echo stripped, so `3. Do not know` is a don't-know; see "Phase 3: what a value_mappings key means" above), and one shared classifier (`hv-lint/_labels.py`, `classify` / `is_non_answer`) reads the label. The classifier is anchored and word-bounded: "American Indian or Alaska Native" is not a skip.
  - **Only two kinds are non-answers**, and only they may lower a severity: *unknown* (don't know, do not / don't remember, refused, unsure, not known, not stated, not specified, a bare "Indeterminate") and *missing* (missing, not asked, not applicable, N/A, blank, not recorded / reported / done / attempted / tested / usable / ascertainable / obtainable, not filled in, did not take / respond / attend, no show, no photo, no data, no responses, contradictory answers). An unknown or missing label is never a clean No.
  - **Hedged** labels record an answer, so they are judged by their row share like any other answer. A hedging word (possible, probable, doubtful, questionable, borderline, suspect, maybe, or the connectors "but", "not now", "unless") makes a label hedged only when it is the answer itself ("Possible", "Maybe", "Probably true", "Possible MI, date unknown") or follows a yes/no opener as a qualifier ("Yes, doubtful", "Yes, but not now", "Present, but not in center", "No, but not sure"). Anywhere else it is part of a category and the label is not judged: "SOME COLLEGE BUT NO DEGREE", "High school, but no degree", "At least 1 hour, but less than 6 hours", "Definite CVA at exam 1, but questionable type".
  - A non-answer word that qualifies an answer does not make the label a non-answer: "Yes, age unknown", "TOOK, TIME NOT RECORDED" and "Present but onset unknown" are affirmative, and "ASTHMA, AGE OF ONSET UNKNOWN", "ISCHEMIC STROKE OF UNKNOWN CAUSE" and "Definite MI, date not available" are not judged. The qualifier is recognised by its place (after an affirmative opener; after a substantive lead and a comma, `;`, `but`, `with` or an opening parenthesis; after `of` or `for`), never by a disease name. "unknown" / "indeterminate" opening a label and naming an attribute of an event that happened is not a non-answer either: "UNKNOWN STROKE TYPE", "Unknown Cancer Site", "Unknown Cardiovascular", "HOSPITALIZED FOR UNKNOWN REASON" and "TREATED FOR UNKNOWN REASON" are not judged, because the event occurred.
  - An affirmative opener whose only qualifier is a non-answer, set off by a comma, `;`, `:`, a dash or a parenthesis ("Yes, unknown", "Yes, refused", "YES, NOT CONFIRMED", "YES - NOT CONFIRMED", "YES, INDETERMINATE", "yes, blank"), is a qualified Yes: hedged, neither a clean Yes nor a don't-know.
  - A non-answer offered as an alternative ("No/Unknown", "No/Not reported", "Yes/Unknown or refused", "Fully paced or unknown", "Fully paced, unknown", "No, unknown", "..., or gonioscopy not done") stays a non-answer.
  - When a label is ambiguous the classifier answers "not judged" rather than a non-answer, because a dropped non-answer code is not reported above INFO and a wrong one would hide data loss.
- **Cohort missing codes**: `hv-lint/baselines/missing_codes.yaml` lists, per cohort, the codes it uses for "missing" that dbGaP leaves unlabelled. Each entry carries its `code`, its `evidence` from the dbGaP cache and the `ruling` that approved it, and an absent or malformed file fails Phase 3 rather than loading as empty (`_missing_codes.py`). An uncoded variable is never overridden: ARIC holds `T`/`F` (True/False) in 149 uncoded variables. On a coded variable whose own dbGaP codes do not label it, a listed code is read as a labelled *missing* value, so dropping it or filtering it out is INFO with no known-issue entry (Anne 2026-10-15: missing -> no row), and a `value_if_unmapped` of PRESENT, ABSENT or HISTORICAL for it is an ERROR. A dbGaP label always wins: ARIC labels `T` "today" in four variables, and those are read by their label. Missing only: a don't-know or refused code is UNKNOWN under the same ruling and does not belong in the file. Approved: CARDIA `M` (unlabelled in 1,246 variables, labelled in none) and ARIC `T` (labelled "Missing" in 283 variables, unlabelled in 31), owner 2026-12-16. A missing code mapped to UNKNOWN through `value_mappings` or `value_if_unmapped` is not flagged, for a listed code or a labelled one.
- **Codes `filter_rows` excludes**: the `filter_rows` of every class derivation that encloses the slot is evaluated for the code (`_expr.filter_admits`). When a filter certainly rejects the code, its rows emit no record at all, so nothing is dropped from a record. The finding says `filter_rows excludes observed value 'X' ("label"): N rows emit no record`, and those rows are left out of the share denominator. Severity:
  - INFO when the value is unknown or missing;
  - WARNING when the value is undocumented on a variable that has labels (a curator question);
  - WARNING, with "; ABSENT for these rows may be lost", when it is a clean No on a status slot (see "Status slots" above): a negative label, or an unlabelled `N` / `0` that the variable's own observed codes read as No (`negative_answer`; see 3.18, **Unlabelled "No"**);
  - INFO otherwise.

  Follow-up wording alone ("hospitalized for ...", "under medical care") exempts nothing: a question worded that way but asked of everyone has a "No" that is a real ABSENT. Only a follow-up that `detect_followup` confirms exempts its "No", and then the "No" is not reported at all (**Not reported** below).

  A filter that cannot be decided for the code (it reads another variable, or does not parse) admits it, so the code is judged as a drop below. "Cannot tell" never lowers a severity.

  `_expr.holds`, the shared evaluator behind `filter_admits`, answers a comparison only in the forms linkml-map compares element by element: `in` / `not in` take a tuple or list of constants, and every other operator takes one constant. A string after `in` (a substring test in linkml-map), a set literal (which raises) and a one-element tuple or list after `==` (compared with the container itself) are "cannot tell" (None), which callers treat as "may hold".
- **`missing_values`**: linkml-map nulls these codes before mapping, so they are not drops. A scalar (`missing_values: 9`, `missing_values: "99"`) is one code, as linkml-map wraps it in a one-item list (`_derivations.missing_values_of`): `"99"` nulls `99`, never `9`. A listed value that means a substantive answer is a WARNING: a real answer is discarded. What it means is read with `_value_keys.resolve_key`, so a label-spelled (`Yes`) or code-prefixed (`1. Yes`) value is read like its code: a documented label that is not unknown or missing, or an undocumented value whose own text reads as a Yes or a No. On a status slot the status floor applies too, with `value_if_missing` as the fallback it is compared with: a Yes nulled with no agreeing fill (none, ABSENT or UNKNOWN) is an ERROR, one filled with PRESENT / HISTORICAL stays a WARNING; a No filled with PRESENT / HISTORICAL is an ERROR. The finding names the `value_if_missing` fill when one is set. A value that is unknown or missing is what `missing_values` is for and is not reported.
- **`value_if_unmapped`**: an unmapped code the filter admits gets the fallback, not null. The finding says `maps observed value 'X' ("label") to value_if_unmapped 'F': N of M rows ...` at the drop tier below, so a substantive answer turned into "Unknown" (CES-D `'0'` "Rarely or none of the time") stays visible. A don't-know or missing answer whose fallback is a status (PRESENT / ABSENT / HISTORICAL) is an ERROR: a don't-know must not become ABSENT.
- **Not reported**: the negative answer of a conditional follow-up confirmed by `check_status_semantic.detect_followup` (3.18 rejects mapping it to ABSENT) on `condition_status` -- not on `exposure_status` or `procedure_status`, where a follow-up's "No" is a true ABSENT and stays reported, and not on any slot outside the status slots -- a value read as negative, or, on a variable with no code labels, an unlabelled `N` / `0` that `negative_answer` reads as No; a code the race/ethnicity sibling slot maps from the same PHV; a severity value whose meaning (`resolve_key`, so `0. None` is read as "None") is none / no / normal, or whose whole label is present / yes / positive (no grade; the status records presence; "Yes, severe" is still reported).
- **Severity by rows lost** (the dropped value's share of the rows the filter admits): ERROR from 50% on a high-impact slot (`race`, `sex`, `annotated_sex`, `ethnicity`, `condition_status`, `exposure_status`, `procedure_status`, `value_enum`), WARNING from 10%, INFO below. Two floors apply whatever the share:
  - **Status answers**: on a status slot (see "Status slots" above), an unmapped substantive answer -- one read as affirmative or negative, or an unlabelled `N` / `0` read as No by `negative_answer` -- is an ERROR when it is a Yes (the condition is lost) and a WARNING when it is a No (ABSENT is lost). `vital_status` is not a status slot and gets no floor. With `value_if_unmapped`, a fallback that agrees with the answer (Yes -> PRESENT / HISTORICAL, No -> ABSENT) loses nothing and keeps the share tier; one that contradicts it (Yes -> ABSENT, No -> PRESENT / HISTORICAL) is an ERROR; any other fallback (UNKNOWN) loses the answer as a drop does.
  - **Documented categories**: on `race`, `sex`, `annotated_sex`, `ethnicity` and `value_enum`, a dropped value the data dictionary documents with a substantive label is at least a WARNING: a rare category (a minority race, one education level) is the answer the slot exists to carry. It is not an ERROR, because the category may have no permissible value in the target enum (a curator decision). An undocumented value (ARIC sex `O`) keeps the share tier.

  When no single code reaches the tier the slot's total loss reaches (three codes of 20% each), the largest dropped code is raised to it and says so; each code's row count travels with its finding, so a code containing an apostrophe still counts. Non-answer labels (unknown, missing) are INFO "likely intentional skip"; a hedged label is an answer and keeps the share tier and the status floors above. Combined labels such as "No/Not reported" are non-answers (missing). Without var_report counts a declared code is still capped at WARNING: nothing says the code occurs.
- **Does not see**: a filter on a variable other than the slot's own (it is undecidable per code, so the code is judged as admitted), and an `expr` slot (3.9 reads `populated_from` + `value_mappings` only).

### 3.10 PHV Data Type vs Slot Role Compatibility

Validates that the dbGaP data type of a source PHV is compatible with the target slot's usage role. Catches adjacent-variable errors where a continuous variable is used where a categorical indicator was needed. Walks every slot at every depth: every `value_decimal` / `value_integer` on main is nested in a Quantity.

- **Enum slots** (`condition_status`, `exposure_status`, `procedure_status`, `sex`, `annotated_sex`, `race`, `ethnicity`, `vital_status`): a bare `populated_from` with no `value_mappings` writes the variable's raw values into the enum, whatever its dbGaP type (ARIC carotid_plaque b0 wrote V1AGE01, an age, into `condition_status`; #879 item 6).
- **Numeric slots** (`value_decimal`, `value_integer`): a variable of type `encoded value` with 2 or more category codes emits the code as a measurement (WHI sleep_duration_daily b0-b5: code 4, "8-9 hours", becomes 4 h). An `encoded` type with no code list is a plain number and is not flagged.
- **Severity**: ERROR

### 3.11 value_mappings Label/OMOP Concept Semantic Alignment

Validates that the source label from dbGaP semantically matches the target OMOP concept. Catches copy-paste swaps where target concept IDs are assigned to the wrong source code.

- **Data**: Extended detail index + OMOP concept lookup (embedded ~43 common concepts; auto-upgrades to full Athena CSV if available)
- **Scope**: every `value_mappings` slot at any depth (nested `Quantity.value_concept` included) whose target is an `OMOP:` CURIE and whose variable has code labels, except status slots (`condition_status`, `exposure_status`, `procedure_status`): status polarity is rule 3.17's. `vital_status` is judged here. A key's source label is what `_value_keys.resolve_key` reads it as, so a key spelled as a label (`Yes`, `1. Yes`) is checked like its code. Without var_report counts, an undeclared key is read as its own text.
- **Severity**: ERROR (it was HIGH, which ranks below ERROR, so the enforced `--fail-on error` gate could never fail on it)

### 3.12 PHV Description vs Concept Domain

Validates that the dbGaP variable description does not conflict with the YAML file's clinical domain (e.g., "carotid" variable in a coronary file).

- **Not checked**: id / visit linkage slots (`id`, `associated_participant`, `associated_visit`): they read the participant id, whose description says nothing about what the block measures (ARIC SUBJECT_ID "... [Heart Failure Hospital Record Abstraction Form, HFA]", FHS idtype "Framingham Heart Study cohort identifier").
- **Ignored words**: a capitalized proper name ending in Study / Form / Questionnaire / Survey / Interview (`_PROPER_NAME_RE`) names a study or instrument, not the subject, so "Heart" in "Jackson Heart Study" or "Heart Failure ... Form" is not evidence.

- **Severity**: WARNING

### 3.13 Condition Null-Default Risk -- retired

Retired: rule 5.8 is the one collection-interval check, for every class, Condition included. 3.13 compared a Condition block's `case()` visit routing against the status variable's `Collected in:` interval in a form no block uses now that visit ids are `uuid5(...)` expressions, so it could not fire. Phase 3 does not run 3.13 and rejects `--check 3.13`.

### 3.14 Unit Conversion Source-Unit Mismatch

Validates that `unit_conversion` blocks specify a `source_unit` consistent with the dbGaP-declared unit for the source PHV.

- **Logic**: Compares `source_unit` against dbGaP unit using a UCUM-to-dbGaP equivalence map (`[lb_av]`/lbs, `kg`/kilograms, `[in_us]`/inches, etc.)
- **Nested support**: Handles `unit_conversion` inside nested `object_derivations`
- **Severity**: CRITICAL if dbGaP unit matches the `target_unit` (data already in target unit, conversion would corrupt); ERROR otherwise

### 3.15 Phantom Code Detection

Against the var_report's observed values, at every depth:

- key observed: no finding. Observed but not in the data dictionary: INFO, its meaning is undocumented. An observed key is documented when `_value_keys.resolve_key` reads it as a declared code: it equals the code or its label, or the var_report's own spelling is the code followed by its label (`1. Yes`, `2 = No`, `2: No` for code `2` = "No"), or a numbered `<code>. <text>` / `<code>) <text>` / `<code> = <text>` / `<code>: <text>` whose text agrees with the code's label (`2. Doctor's office` for "Doctor office"). An observed `N` the dictionary does not declare is still reported; an observed `2 = Maybe` for 2 = "No" is a contradiction (below).
- key equal to an observed value except for case or spacing: **ERROR**, it never matches (linkml-map compares exact strings);
- no key of the slot matches any observed value: **ERROR**, unless it is a severity slot whose observed values all read (through the resolver) as "none" (MESA copd b5 / b17);
- key neither observed nor declared: INFO (dead defensive key). A declared code no row carries is not reported.
- key numbered with a declared code whose text contradicts that code's label (`1. No` or `1 = No` for 1 = "Yes", or `9. Other` for a code 9 declared with an empty label; see "what a value_mappings key means", step 3): **ERROR**, with or without var_report counts, and reported by nothing else in 3.15. The code and the text name different answers, so neither may be trusted until a person rules which one the rows mean.
- Without var_report counts: a key that is not a declared code or its label is a WARNING. A `"<code>. <label>"` key is not accepted as a declared form, because no observation shows the data spells codes that way.
- **Uncoded variable**: when every declared code is a non-answer (a sentinel such as FHS B350's `'.'` = "UNKNOWN") and the var_report counts non-null rows (`n` > 0) but no coded value, the values are numbers or text the codes do not describe. The declared codes are not its universe, so its keys are not checked against them: one INFO "keys unverifiable" per slot. With `n` = 0 (or unknown), the WARNINGs above stand.

### 3.16 Quantity Missing Unit

A measured value -- a Quantity with `value_decimal` or `value_integer` -- must have a `unit`. Its value cannot be interpreted without one, and a block that converts the value (`* 38.67`) without stating the unit is a silent scale error.

- **Checks**: every depth (a Quantity inside a MeasurementObservation inside a Set included)
- **No unit**: no `unit` slot, or a `unit` slot with no effective source (`unit:` null, `unit: {}`, `unit: {value: null}`, an empty `expr`): `_derivations.winning_source` is the implicit same-name column, which no dbGaP table has, so the record carries no unit ("a unit slot with no source, so no unit")
- **Allowlist**: `UNITLESS_OBSERVATION_TYPES` in `validate_semantic.py`, for a genuinely dimensionless observation_type; empty today. A dimensionless value can instead carry the UCUM unit `1`.
- **Severity**: ERROR

### 3.19 Empty Source Variable, or No Value Slot

A record that carries no value is emitted once per row with nothing in it: a Condition with no status, a MeasurementObservation whose Quantity has only a unit. Two arms:

- **Empty source**: a block, a top-level class of a multi-class block, or a nested class at any depth whose source variables ALL have no value at the cohort's pinned release (var_report `n` = 0).
- **No value slot**: a MeasurementObservation, MeasurementObservationSet, Observation, SdohObservation or Quantity, top level or nested, none of whose value slots (`value_*`, a Set's `observations`) reads a source variable or a literal. It reads no value phv, so the first arm cannot see it (ARIC insulin_blood b3, whose `value_quantity` is commented out pending #410). Person, Visit, ResearchStudy, Condition and the other classes whose record is itself the datum are not judged. The outermost such class is reported, not the classes inside it.

- **Source variables**: the phvs the class reads, minus `id`, `associated_*`, `age_*` and the phvs under `joins:` (`_known_issues.value_phvs`, the block identity's own definition); a participant, a visit, an age and a join key are not a value.
- **Granularity**: a whole block is reported once. Otherwise each empty top-level class and each empty nested class is reported on its own (MESA spirometry b0 / b2: the predicted-FVC and predicted-FEV1 observations, while the Set's measured values have data).
- **Unknown is not empty**: a phv with no var_report entry (its table has no var_report), or a coded variable whose var_report has no `<stat>`, has an unknown n and keeps its class from being reported. On main 2a28934a, 15 of the 6,260 blocks that read a value phv (of 6,435 blocks) read one with no var_report entry, all CARDIA, and none of those 15 reads a phv with a known non-zero n, so the empty-source arm cannot judge them.
- **Data**: needs `n` for uncoded variables in the value-count index; an index holding coded variables only fails the run ("3.19 cannot run").
- **Measured** on main c0307803: 33 findings, all n = 0 at the pinned release -- the 27 blocks and 4 nested observations #884 sections 7 and 8 list, and ARIC creat_bld b6 / b22 (CELB15J1 / CELB15I1, n = 0 at v8, n = 1 at v9; `pending` under #884). Nothing else. On main 2a28934a: 3 findings, creat_bld b6 / b22 and insulin_blood b3 (no value slot; `pending` under #410).
- **Severity**: ERROR

### 3.17 Status Polarity

Validates that a status slot (`condition_status`, `exposure_status` or `procedure_status`, the slots whose range is the status enum -- see "Status slots" above; `vital_status` is not one) read with `populated_from` + `value_mappings`, at any depth, nested classes included, does not map a code to the opposite of what dbGaP says it means.

- **3.17a (meanings)**: each key is read with `_value_keys.resolve_key` -- its code's label, the declared label it spells (`No`, `1. Yes`), or its own text -- and classified by the shared `_labels.classify`. ERROR when:
  - a key read as negative (no / never / none / not taking) maps to PRESENT or HISTORICAL;
  - a key read as affirmative ("Yes", "Yes, now", "Taking", "Present", "Positive") maps to ABSENT;
  - a key read as don't-know / refused (unknown) or missing / not asked (missing) maps to PRESENT or HISTORICAL: an answer the participant did not give must not assert the condition. A non-answer mapped to ABSENT is not judged here (3.9 reads non-answers and fallbacks).
  - Hedged labels ("Yes, not now", "Yes, doubtful", "Possible", a yes/no answer qualified by "but", and an affirmative whose only qualifier is a non-answer, "YES, NOT CONFIRMED" or "Yes, unknown") and time-limited negatives ("Not present now, formerly definite", "No longer") are not judged, because HISTORICAL may carry them and the label does not stand behind either answer. An affirmative that carries a detail ("Yes, age unknown", "Present but onset unknown") is affirmative. Combined labels such as "No/Not reported" are missing: mapped to PRESENT they are an ERROR.
  - A negative key on a conditional follow-up (3.18) is not reported on `condition_status`: "No" to "hospitalized for MI?" mapped PRESENT is right, the person had the MI. On exposure and procedure status a follow-up's "No" is a true "No", so "No" -> PRESENT is reported there.
  - A key the data does not hold and no declared code or label names is not judged: it never fires.
  - Accuracy depends on `_labels.classify`: a label whose non-answer word only qualifies the answer ("ASTHMA, AGE OF ONSET UNKNOWN", "UNKNOWN STROKE TYPE") must not classify as a non-answer, or this arm reports a correct mapping.
- **3.17b (unlabelled 1/2 flags)**: the variable has no code labels, its var_report shows codes 1 and 2 but never 0, and it is mapped `'0': ABSENT, '1': PRESENT`. `'0'` never fires and the "No" of a 1 = No / 2 = Yes flag is emitted PRESENT (CARDIA endpoint flags, fixed in 72d11db1). Needs the value-count index.
- **Codes the filter rejects**: a code the enclosing `filter_rows` certainly rejects (`_expr.filter_admits` is False) emits no record, so it has no polarity to judge and is skipped (3.17a; 3.17b requires `'1'` to be admitted). A filter that cannot be decided keeps the code in.
- **Cannot see**: dbGaP labels that are themselves inverted (ARIC ECGMI32/41, COMPLQ01). Those fire on a correct mapping and are listed in `hv-lint/baselines/known_issues.yaml` as `dbgap-error` (#869) or `pending` (#873, COMPLQ01); report them in `transform_assessment/dbgap_errors_to_report.md`.
- **Known issues**: `hv-lint/baselines/known_issues.yaml` (assumption A7).
- **Severity**: ERROR (enforced in the Phase 3 gate)

### 3.18 Conditional Follow-up Mapped to ABSENT

Validates that `condition_status` (the status slot other than `exposure_status` / `procedure_status`) does not map `'0'` (or a "No" code) to ABSENT when the variable is a follow-up asked only of people who reported the condition -- "Hospitalized for MI?" after "New MI? Yes". Its "No" means "had it, not hospitalized"; ABSENT records "no MI" for people who had one (CHS MIHOSP/ANHOSP/CHHOSP/STHOSP/TIHOSP, fixed in 5bdff784).

- **Sibling**: an earlier coded yes/no variable in the same table naming the same condition (fixed vocabulary: MI, angina, stroke, TIA, heart failure, COPD, emphysema, bronchitis, asthma, diabetes, hypertension, AF, PAD, VTE, LVH, CHD, cancer, kidney disease), not itself worded as a follow-up, not about a relative, not a "form present" flag, and not from another exam of the same table.
- **Signal (a), counts**: the variable's var_report n is between 0.5x and 1.1x the sibling's "yes" count, the sibling is answered "yes" by at most half its respondents, and that "yes" count is at least 5 (MIHOSP59 n = 38, NEWMI59 yes = 38).
- **Signal (b), wording**: "hospitalized", "hospital for", "treated in", "seen by", "how old", "under medical care", "emergency room".
- **Signal (c), gate question**: when no sibling matches (a), a variable worded as an item of a branch (its description starts with "for": "FOR DIABETES"; or has (b)'s wording: "HOSPITALIZED FOR HEART ATTACK") is a follow-up when its gate -- the nearest earlier coded variable of the table asked of more than 1.1x as many people -- names no condition, has a "yes" code, is answered "yes" by at most half its respondents and at least 5 times, and the variable's n is between 0.8x and 1.1x that "yes" count (CHS DIABF38 n = 792 under DIETF38 "follow a special diet?" yes = 921; ARIC IFIA06A n = 355 under IFIA05 "hospitalized in the past four weeks?" yes = 360). Over every coded condition variable of the eleven pinned releases it matches 8, all diet-reason or hospitalization-reason items; over the 3,240 status slots on main 2a28934a (slot derivations at any depth named `*_status` that read a phv) it changes 2 (DIABF38, IFIA06A). The finding says "gate question". A same-condition sibling with a count match (a) outranks a gate, so a variable both match (CHS DIABO38: DIABET37 and the gate OFFDIT38) keeps the sibling's evidence.
- **Unlabelled codes**: on a variable dbGaP publishes without any code labels, every code mapped to ABSENT counts: nothing but the mapping says what the code means, and ABSENT emitted for a follow-up's respondents is the defect whatever the code is (fail safe; IFIA06A, observed N / Y / U). An unlabelled code of a variable that HAS labels is not read as "No": its meaning is a curator question (CARDIA A12CB* `'0'`, #873 Q19). `'0'` mapped to ABSENT still always counts.
- **Unlabelled "No" (`negative_answer`)**: where a rule must know that an unlabelled code is the "No" (3.9's follow-up exemption), the variable's own observed codes decide. `N` reads as "No" only when `Y` is observed beside it, `0` only when `1` is, and every other observed code is either a non-answer by its own text (`Unknown`, `Refused`) or rarer than both members of the pair. IFIA06A (N 291 / Y 52 / U 12) reads `N` as "No"; ARIC HF_HX (N 2,332 / Y 2,933 / U 3,425) does not, because a third code as common as an answer may be the variable's real "No". Any other shape, or no observed codes, reads nothing as "No", so the code is reported rather than excused.
- **Does not see**: the meaning of an unlabelled residual code. `U` in IFIA06A is admitted by its count, not by its meaning; a study whose rare third code is its real "No" would be misread.
- **Scope**: every `condition_status` slot at any depth, nested classes included (`exposure_status`, `procedure_status` and `vital_status` are not checked). A key counts when `_value_keys.resolve_key` reads it as negative (its code's label, a label it spells such as `No`, or its own text), when the variable has no code labels, or when it is `'0'`. A key the enclosing `filter_rows` certainly rejects emits no record, so it is not counted as mapped to ABSENT; a filter that cannot be decided keeps it in.
- **Sibling "yes" counts** read each observed value through the same resolver, so a var_report that records labels (`Yes`) rather than codes still gives the sibling a "yes" count.
- **Rule**: flag on (a) or (c); (b) plus a sibling is used only when the cohort has no value-count index. When counts exist they decide, so an interval question asked of everyone ("since your last exam, were you hospitalized for heart failure?") is not flagged.
- **Not checked**: drug and procedure status (a "taking meds for diabetes?" follow-up asks about the drug itself, so its "No" is a true ABSENT; `FOLLOWUP_NO_IS_ABSENT_SLOTS`), and confirmation / adjudication follow-ups ("CONFIRMED: ATRIAL FIBRILLATION"), whose "No" re-decides the condition.
- **Known issues**: as 3.17.
- **Severity**: ERROR when (a) and (b) both hold, or (c) holds (a gate count match is confirmed by the item's own branch wording, so a baseline update must not absorb it); WARNING otherwise. The finding names the sibling or gate and both counts.

---

## Phase 4: Regression Detection

> **Status**: NOT YET IMPLEMENTED

### 4.1 Branch Regression Check

Compare Phase 1-3 error counts between `main` and the PR branch. Block merge if new errors appear.

- **Trigger**: `pull_request` events only
- **Method**: Run full validation on both branches, diff the error sets
- **Severity**: HIGH

---

## Phase 5: Visit Structure Validation

**Scripts**: `hv-lint/phase-5/validate_visit_structure.py` (checks 5.0-5.4, 5.6, 5.8-5.12)
**Dependencies**: PyYAML
**Data**: `--cache-dir` (default `hv-lint/dbgap-cache` through `run_phase5.py`): the PHV index for check 5.3 and the PHV half of 5.4, the detail index for 5.8, after the release check above. Without it those checks do not run and the run fails. There is no visit cache and no `--visit-cache` option.
**Files read**: the files linkml-map reads for each cohort, through `_paths.spec_files`: every `*.yaml` and `*.yml` under its study folder (A11), recursively, except a settings-only file (a `_`-prefixed file with no `class_derivations`, such as `_ids.yaml`, which dm-bip merges into every spec of its cohort; rule 2.15 reads it and the text-format checks lint it). A `_`-prefixed file that does carry class derivations is a spec and is read. A `_`-prefixed file that cannot be parsed is treated as a settings file: Phase 5 skips it and does not report `Could not parse _ids.yaml` (rules 1.0 and 2.15 report its parse failure). A non-`_` file that cannot be parsed is still the 5.0 `Could not parse <file>` ERROR.

Phase 5 is the first **cross-file** validation phase. It builds a per-cohort visit registry from the cohort's Visit blocks and validates all measurement and condition transform files against it. A Visit block is any top-level block whose `class_derivations` (mapping or list form) holds a `Visit` class, in **any** spec file of the cohort: `visit.yaml` by convention, but `visit.yml`, another name, or a file in a subdirectory counts the same way, because linkml-map merges every spec file of the cohort. The file name decides nothing. A file named `visit.yaml` that holds entity blocks is scanned like any other spec, so 5.2, 5.8, 5.10 and 5.12 check its `associated_visit` references.

### Visit Registry

At startup, Phase 5 parses every spec file of the cohort and extracts, from each Visit block it finds:
- All Visit block IDs (static `value:` or dynamic `uuid5()` expressions)
- Visit labels (human-readable names extracted from case() expressions with suffix concatenation)
- PHT accessions (`populated_from`)
- Age formulas and their referenced PHVs

Two visit ID strategies are supported:
- **Static IDs**: `id.value: "ARIC EXAM 1"`
- **Dynamic UUIDs**: `id.expr: uuid5("...", str({phv}) + ":" + case(...) + " EXAM N")` -- labels extracted from case() result strings combined with suffix strings

Findings on a Visit block are reported on the file that holds it. When the Visit blocks of a cohort span several files, a 5.1 duplicate names the other block as `block N of <file>`; 5.2's "not found in ..." lists every file that holds Visit blocks.

### Visit Label Extraction from Expressions

Expressions are parsed with `ast` by the shared enumerator `hv-lint/_visit_ids.py` (also used by 1.8 and 5.11), not by regex. Every value an `id` / `associated_visit` expression can emit is enumerated: case() arms, `+` concatenation (so FHS visit.yaml's `case(...) + ' EXAM 7'` inside a uuid5 seed composes), and the uuid5 seed's `str({phv})` placeholders. Comparison operands are never labels. A `(True, ...)` arm of a case() that has other non-None arms is a fallback **only for the codes that no enclosing or earlier condition of the expression names** (the literals each condition compares a variable with). A code the expression names and routes to the arm on a certain path is the arm's intended input, so the arm's value is an ordinary label for that code, exactly as if the arm tested it: `case(({x} == '1' or {x} == '7', ... case(({x} == '1', 'A'), (True, 'B')) ...), (True, None))` yields `B` as `({x} == '7', 'B')` would. "Certain path" means every enclosing condition and every earlier arm's condition is decided for the code; when one cannot be decided (it also tests another variable, or the comparison depends on the loader's column type) the arm stays a fallback for that code, so "cannot tell" never removes a fallback finding. A code no condition names still reaches the arm as a fallback, so a real catch-all (a flat `(True, 'UNKNOWN')`, or a nested one under a guard that does not name the code, such as `{x} != '3'`) is a fallback. The label sets 1.8 compares, and the id sets 5.1 and 5.2 compare, leave fallback values out; instead 5.1 compares the ids fallback arms emit on observed codes (below), 5.2 counts a Visit block's reached fallback as a defined id, and 5.2 checks an entity's fallback against its own table's Visit blocks. An expression the enumerator cannot parse is reported as 5.12, never skipped silently.

Every id-like slot is read from the source linkml-map evaluates for it (`_derivations.winning_source`): a `value` that is not None outranks `expr`, which outranks `populated_from`. An `expr` beside a set `value` is dead and is not read by 5.1, 5.2, 5.8, 5.10, 5.11 or 5.12.

### 5.0 No Visit Blocks / Phase 5 Did Not Run

Flag a cohort that has an ingest directory but no Visit block in any of its spec files: none of 5.1-5.12 ran for it ("No Visit block found in any spec file for cohort <C>, so Phase 5 DID NOT RUN for it"; when some of its specs could not be parsed, the message adds how many). That is an ERROR that fails the run regardless of `--fail-on`, whether the cohort was named with `--cohort` or found under `--cohort all` (CI lints `all`, so deleting the cohort's Visit definitions fails CI). So is a named cohort with no ingest directory, and any spec of the cohort that cannot be parsed (`Could not parse <file>`, on that file; the file that holds the Visit blocks included), under any `--cohort`.

Every Phase 5 finding that reports a check that did not run is marked with `_known_issues.mark_unrun`: the 5.0 findings above, the release check (no declared release, or a cache built from another release), a missing or mismatched value-count index, a missing or mismatched PHV index, a missing or mismatched detail index, and no `--cache-dir`. No known-issue entry can silence one, each run that has one gets the `KI` CRITICAL "N check(s) did not run", and `HVLINT_UPDATE_BASELINE` / `HVLINT_PRUNE` refuse to write from that run. When a run both has blocking findings and a check that did not run, it states both.

- **Severity**: ERROR that fails the run as an unrun check: a cohort-level finding (`<C>-ingest/ | cohort`, or `phs######.v#/ | cohort`) for a cohort with no Visit block or a missing study folder; on the file itself for a spec that cannot be parsed (including one that is not valid UTF-8)

### 5.1 Visit ID Uniqueness

Across a cohort's Visit blocks (in whatever spec files hold them), no two Visit blocks should produce the same visit ID. A duplicate whose other block is in another file names it as `block N of <file>`.

- **Static IDs**: exact string comparison.
- **Dynamic IDs**: uniqueness check on the exact ids the blocks emit (uuid5 is deterministic): the uuid5 namespace and the seed text as written, which linkml-map hashes unnormalised, every `str({phv})` placeholder counted as one placeholder whatever column it names (`_visit_ids.IdValue.key`; 5.11 judges the column). Two seeds that differ only in spacing or the `:` separator (`':X'`, `': X '`, `'X'`) are three distinct ids, not duplicates, even though they share the label `X`. A static `value:` id is one plain-string id, and a block whose id expression does not parse is compared by label. The comparison uses non-fallback ids; fallback arms are compared by the rows that reach them (next bullets). The message names the shared label.
- **Same table, ERROR**: two blocks of the SAME table emit one id, so the table yields two Visit records with one id. Reported on every block of the table except its anchor. The anchor is the block with the smallest known-issue identity, as 1.2 anchors a duplicate group, so reordering the Visit blocks keeps the entry even when the blocks emit different label sets.
- **Fallback arms, same table, ERROR**: for each observed code of the variable a block's case() switches on (the var_report value counts) that reaches the block's `(True, ...)` arm and that its own `filter_rows` may admit, another Visit block of the SAME table duplicates the fallback id when its `filter_rows` may admit the code and its id may take the same uuid5 namespace and seed parts there. That table yields two Visit records with one id, so this is the same-table ERROR, with the same anchor, worded "Duplicate visit label '<label>' -- also in block N, from the same table <pht>, through a (True, ...) fallback arm". The reaching codes are shown as an example, outside the fingerprint. The other block's id may come from its own fallback arm or from an ordinary arm or static id. When the reach cannot be evaluated (no value counts, or conditions on more than one variable) a shared id is reported, since that cannot be told apart from a duplicate. An id both blocks emit through ordinary arms is the id comparison's finding and is not reported twice. Blocks of different tables are not compared through fallback arms.
- **Several tables, WARNING**: blocks of DIFFERENT tables emit one id. This is a multi-table visit by design, and every table emits a Visit row with the same id. Reported on the anchor of each further table, listing the distinct tables in pht order. The ages of the tables decide which of two messages is used:
  - **"duplicate Visit rows: same id and same age from N tables"**: every table gives the same `age_at_visit_start` and `age_at_visit_end`. The rows are duplicates of one Visit. The message quotes the age expression once.
  - **"conflicting Visit rows: same id with different ages"**: the tables give different ages, so the rows sharing one id disagree on when the visit happened. The message names each table with its age expression as written (`<pht> '<start>'`, followed by `to '<end>'` when the end differs from the start).
- **Age comparison**: the expressions are compared with table qualifiers dropped: `{phtX.phvY}` equals `{phvY}`. A dbGaP PHV belongs to exactly one table, so the qualifier never names a different column. A block that reads its own table qualified, a block that reads it unqualified, and a block that reads it through a join all compare equal. Comparison is textual after that: two expressions that compute the same number in different ways are reported as conflicting.
- **Not checked**: whether the tables' rows actually reach the same participants, or whether a "no age" table could be given one.
- An id group that mixes same-table and multi-table blocks gets both findings, pair by pair.

### 5.2 Visit ID Referential Integrity

Every `associated_visit` value or case() target in measurement/condition files must resolve to a visit ID defined by one of the cohort's Visit blocks.

- **A reference resolves by exact id, not by label**: the id linkml-map computes, the uuid5 namespace and the seed text it hashes as written, every `str({phv})` placeholder counted as one placeholder (`_visit_ids.IdValue.key`, as in 5.1). The label (the seed's literal text, `:` and outer spaces stripped) is used only in messages.
- **Defined ids**: the non-fallback ids of every Visit block, plus each Visit block's fallback id that observed codes reach after the block's own `filter_rows` (those Visit rows really are emitted). A Visit fallback whose reach cannot be evaluated adds nothing. A Visit block whose id expression does not parse (5.12) defines its labels, so a reference with one of those labels resolves.
- **Static references** (`associated_visit: {value: ...}`): the string is one plain-string id, so it must exactly equal a plain-string id a Visit block emits (a static `id.value`, or a plain string its `id` expression returns). A static value does not resolve against a uuid5 Visit that shares only its label. ERROR otherwise.
- **Dynamic references**: every id an entity's non-fallback arm emits must be a defined id. WARNING otherwise, whatever the label says: there is no wording-based downgrade (a label containing "UNKNOWN", "DEFAULT" or "OTHER" -- "GRANDMOTHER INTERVIEW" -- is judged like any other). When no Visit block emits the label at all, the message is "label '<label>' not found in <file>". When a Visit block emits the label under a different seed (`': X '` against `':X'`), the message names both ids -- "label 'X' emits uuid5('<ns>', '{id}: X '), but the Visit blocks emit uuid5('<ns>', '{id}:X')" -- because the rows link to a Visit that does not exist. An entity expression that does not parse is compared by label.
- **Entity fallback arms** (`(True, 'FHS UNKNOWN VISIT')`): every fallback label is judged against its own table only (#894 D3). It is defined only when a Visit block on the SAME `populated_from` table that reads every row the entity block reads (no `filter_rows`, or one identical to a filter of the entity block) emits it: an identical id expression (compared as a parse tree, so whitespace and quote style do not count), or certainly the same uuid5 namespace and seed parts on every observed code that reaches the fallback. "Certainly" means the Visit block gives exactly one id on that code: an arm that also tests another variable (`{S} == 1 and {Q} == 1`) is not certain and does not define it. A label of another table, filtered or not, never defines an entity fallback, and neither does the cohort-wide label set. An undefined fallback is evaluated against the value counts of the variable the case() switches on, after dropping the codes the entity block's own `filter_rows` certainly rejects (a filter that cannot be evaluated on the code keeps it). WARNING when observed codes reach it, naming the codes and rows, and WARNING when the reach cannot be evaluated (conditions on two variables, no counts). A fallback no observed code reaches is not reported, nor one a same-table Visit block defines (FHS cesd_score b0 and b1, whose expressions equal the Visit blocks of pht000160 and pht000172), nor one only codes the block filters out reach (FHS hypert_trt b38).
- **A `(True, ...)` arm reached by a named code is a label, not a fallback**: FHS blood_pressure b54-b58 (pht009761) write `case(({idtype} == '1' or {idtype} == '7', uuid5(... case(({idtype} == '1', 'FHS OFFSPRING'), (True, 'FHS OMNI 1')) + ' EXAM N')), (True, None))`. The inner `(True, 'FHS OMNI 1')` arm is reached only by code 7, which the enclosing guard names, so `FHS OMNI 1 EXAM N` is an ordinary label, judged like `({idtype} == '7', 'FHS OMNI 1')` would be: the cohort-wide label set defines it (pht003099's Visit blocks), and there is no finding. Writing the arm either way gives the same result, defined or not. A `(True, ...)` arm that a code no condition names can reach is still a fallback and is judged against its own table only (#894 D3, the bullet above).
- **Comparison semantics**: case() conditions are evaluated by the shared evaluator (`_expr.holds`, see 3.9), as linkml-map compares: `==` coerces a numeric string, `in` does not. A condition that cannot be decided for a code counts as both taken and not taken, so the code may reach the fallback.
- **Severity**: ERROR for static mismatches; WARNING for dynamic id mismatches (a label never defined, or defined under another seed) and for reached or unevaluable entity fallbacks.
- **Not checked**: whether a Visit defined on another table is reached by the same participants. The `(True, ...)` arm is treated as a label only on a certain path: if an enclosing or earlier condition cannot be decided for the named code, the arm stays a fallback for it (fail safe).

### 5.3 Visit/PHT Consistency

> **Requires**: `--cache-dir` (the declared release's PHV index)

Validate that every Visit block has a `populated_from` PHT, that it is a well-formed accession, and that the table exists in the PHV index of the release being linted. The PHT set comes from the PHV index -- the same source rule 3.2 uses.

- **Severity**: ERROR for all three

### 5.4 Age Formula Structural Check

Validate that `age_at_visit_start` and `age_at_visit_end` expressions are present and structurally sound.

- **Checks**: Age slot presence, PHV validity against the PHV index (`--cache-dir`), unit conversion (`* 365` for years-to-days). The age-slot and `* 365` checks need no cache and run even when the index cannot be read.
- **Severity**: INFO for missing age slots (age is optional on BDC-HM Visit); ERROR for invalid PHVs; INFO for missing `* 365`

### 5.5 and 5.7 (removed)

Both checks validated transform specs against a visit cache generated by regex-matching dbGaP variable names and table descriptions. That is an inference, not a published visit list, so they were removed together with the cache. Their numbers are not reused.

### 5.6 Orphan Visit References

Detect Visit IDs defined by a Visit block but never referenced by any measurement or condition transform file.

- **Severity**: INFO (orphan visits may represent future work)

### 5.8 Collection Interval Mismatch

Validates that data PHVs used in transform blocks are actually collected at all visit phases the block's `associated_visit` case expression routes to, based on `coll_interval` metadata from dbGaP.

- **Logic**: For every `associated_visit` case() expression at any depth (top-level classes and nested class derivations alike), reads the phase each reachable arm's label names, loads each data PHV's `coll_interval` from the detail index, and flags uncovered phases. The data PHVs of a class are its own non-administrative slots and those of its nested class derivations (a `Quantity`'s `value_decimal`), except a nested class with an `associated_visit` of its own, which is judged against that one.
- **Labels**: a label names a phase only through the cohort's own interval vocabulary: every token of every parseable `Collected in:` interval in the cohort's detail index, plus the sub-phases the cohort declares. The phase is the label's one word in that vocabulary, wherever it stands (`COPDGene P2` -> P2, `V2 FOLLOW UP` -> V2). A label with no such word, or with more than one, is not judged, and the cohort gets one INFO, "5.8 not applicable to N visit label(s) of cohort <X>: no single word of the label is a phase of its collection intervals (...)", with the labels shown as an example outside the fingerprint. A label convention the vocabulary does not cover (`NEW VISIT 1` against intervals `V1 V2`) is therefore reported as not judged, never as a mismatch. Every COPDGene label (P1, P2, P3, P3B) is judged.
- **Unreachable arms**: an arm whose condition no row the class's `filter_rows` admits can satisfy is skipped (each condition variable is tried on every literal it is compared with, plus a code no condition names; the arm is skipped only when the filter rejects every binding that takes it). A filter that cannot be evaluated keeps the arm.
- **Severity**: ERROR for Measurement/Observation/DrugExposure (null -> NaN rows). For a Condition, the severity depends on what linkml-map writes to `condition_status` on a row whose data PHV is null:
  - **CRITICAL**, when the status gets a value the source did not give. A null `populated_from` value skips `value_mappings`, and `value_if_missing` then fills the status, so the row asserts that value (a false `ABSENT` when it is `ABSENT`). For an `expr` status, which `value_if_missing` does not apply to, CRITICAL when the expression gives a value from the null: the message says what it "comes out" as.
  - **CRITICAL, fail safe**, when an `expr` status's result cannot be determined: the expression reads a variable that is not null at every uncovered phase, it raises, or linkml-map cannot be imported. The message then says only that the status is computed from a null source.
  - **WARNING**, when the status comes out null. This covers a `populated_from` status with no `value_if_missing`, and an `expr` that gives None from the null. A null required slot is rule 2.12's to report. The visit mismatch is still reported here because the block emits Condition rows at a phase where the variable was not collected.
  - **WARNING**, when `condition_status` does not read the PHV (the PHV feeds another slot, such as an onset age), or the block has no `condition_status`. The message says "condition_status does not read <phv>".
- **How an `expr` status is evaluated**: as dm-bip runs linkml-map: `eval_expr_with_mapping` with `strict=True` and `NULL` bound to None. Every variable the expression reads -- each `{ref}` and each bare (unbraced) name that is not a called function -- is bound to None when it is the PHV being judged, or a PHV whose `coll_interval` covers none of the uncovered phases. Nothing else is bound, so an expression that reads any other variable, braced or bare, raises an unbound-name error. An error, an unbound name, or an empty-string result means the outcome cannot be told: CRITICAL, fail safe. A table-qualified `{pht.phv}` is never bound, so it is always unknown.
- **Availability**: only the `Collected in: P1 P2` format is read, which only COPDGene carries (1,003 of 1,052 variables). FHS (39,202 variables), ARIC (20) and CHS (2) carry free-text intervals that name no phase; CARDIA, HCHS, JHS, LTRC, MESA, SPIROMICS and WHI carry none. For all ten the rule emits one INFO finding, "5.8 not applicable for cohort <X>: no collection-interval metadata", so a 5.8 pass is not read as coverage. It is INFO, not WARNING: a fact about a cohort's dbGaP metadata is not a defect, and a WARNING would live in the ratchet as a baseline row. Until a proxy exists (dataset naming, var_report presence per visit), #782 addendum B option 3 stands: a one-time manual audit of their multi-visit Condition blocks.
- **A variable with a value on every row**: dbGaP's `Collected in:` is sometimes narrower than the data. When a variable's var_report non-null n equals its table's row count -- the n of the table's participant-ID variable (5.11's `participant_ids`), which every row carries -- and the table also holds rows at the uncovered phases (another of its variables was collected there), the variable is not null at them, and the mismatch is reported at **INFO** ("... has a value on every row. Check that the value at [P1] is real, not a fill") instead of the severity above. Not on a single-phase table, where a complete variable under the wrong label is exactly the defect, and not for a variable that feeds a Condition's `condition_status`, where the severities above judge a fill. The row count is never the largest n of any column: on a table where every column has gaps, that column would be exempted while it has nulls. A table whose participant ID has no n, or a stats index built without n for every variable, exempts nothing. INFO rather than silence because n counts a fill (`0`, `-9`) as a value, and no rule checks fills yet. COPDGene `days_since_baseline` (phv00568802, "Collected in: P2 P3", n 22,022 = the table's `SUBJECT_ID` n) is the case this was written for: its P1 value is 0, a real value.
- **Sub-phase expansion**: a sub-phase is covered by its parent's interval only for the cohort that declares it, in `_visit_ids.SUB_PHASES_BY_COHORT` (COPDGene P3B under P3). This is per-cohort data, not logic. `_visit_ids.expand_ci_phases(phases, sub)` takes the cohort's map as a required argument; `None` means no sub-phases. There is no merged all-cohort map.
- **Rule 3.13 is retired**: 5.8 is the one collection-interval check, for every class.

### 5.9 Visit uuid5 Format Compliance

Validates that visit IDs use deterministic `uuid5()` expressions rather than plain `value:` strings. Plain value strings produce fixed IDs shared across all participants, breaking entity-level visit joins.

- **Sub-checks**:
  - **5.9a (Visit blocks)**: Visit block `id:` uses `expr:` with uuid5
  - **5.9b (entity files)**: `associated_visit` uses `expr:` with uuid5
- **Severity**: ERROR

### 5.10 Visit uuid5 Namespace Consistency

Validates that all `uuid5()` expressions use the canonical bdchm namespace URL `https://w3id.org/bdchm/Visit`. Mismatched namespaces produce incompatible UUIDs that silently break visit-entity joins.

- **Sub-checks**:
  - **5.10a (Visit blocks)**: Namespace URL in Visit block uuid5 expressions
  - **5.10b (entity files)**: Namespace URL in every `associated_visit` uuid5 expression, at any depth (nested class derivations included)
- **Comparison**: the namespace of every value the shared enumerator reads from the expression must EQUAL the canonical URL; `https://w3id.org/bdchm/VisitX` and `https://w3id.org/bdchm/Visit/` are other namespaces. An expression the enumerator cannot read falls back to a substring test, so an unreadable form is never passed silently (5.12 reports it too).
- **Severity**: CRITICAL

### 5.11 Participant / Visit Seed

The variable that seeds a participant or visit uuid5 must be the table's participant ID. For every Visit `id`, `associated_visit` and `associated_participant` at any depth, the `str({phv})` seeds are read by the shared enumerator and checked BY NAME against the detail index:

- (a) the seed is not a participant ID. FHS `IDTYPE` / `idtype` is the cohort code (0/1/2/3/7/72), so every row of the block collapses onto one fake participant per code (#882);
- (b) the visit seed does not contain the participant seed at the same level (a nested class inherits the participant of its parent);
- (b') a visit seed beyond the participant seed -- a per-row key -- is itself a participant ID, is a variable of another table than the class's own, or reads as a code (a sample, family, cohort, type or group token in its name or description: FHS `idtype`), which is an ERROR. A table with several rows per participant (an event or contact table) keys one Visit per row: participant seed plus a row-level variable of the same table (JHS AFU, `SUBJECT_ID` + `str({TIME})` on pht008725; owner decisions 2026-12-11 and 2026-12-14). Each accepted table and key is a **WARNING** once ("visit ids on <pht> key each row on <phv> ... one Visit per row"), so every new per-row key is reviewed into the warning baseline; an INFO would let a wrong key, such as a measurement value, pass unseen. Nothing yet checks that the key varies per contact or that a long table keys per row at all; that is the long-table Visit check, not this rule;
- (c) an unqualified seed is on no table of its class or the classes enclosing it, or on a re-joined (ambiguous) table, as 3.5 reads it: the bare reference is None or raises, so participant and visit are emitted empty or the row fails (FHS bdy_hgt b42).

**Which variable is the participant ID comes from the cohort's detail index, not a name list** (`participant_ids`), so a new study whose subject ID is named anything (`PARTID`) is checked without an edit here:

- **Study subject ID.** dbGaP requires every subject-level dataset to carry the submitted subject ID, so the variable NAME present in the most of the study's tables is that ID. Sample, family and cohort/group-code names (`SAMPLE_ID`, `FAMID`, `idtype`, ...) are not candidates. The winner must be in a strict majority of the tables and strictly ahead of the runner-up.
- **A table without it** (the dbGaP Subject and sample-mapping tables, a GENEVA or ESP table) keys its rows by an identifier of its own: there, a seed whose name or description reads as an identifier (`id`, `identifier`, `subjid`) and not as a sample, family or code is accepted (CARDIA `New_SUBJID` "Subject ID (GENEVA)", `GENEVA_ID`). In a table that HAS the study subject ID, only that variable is accepted.
- **`dbGaP_Subject_ID`**, the column dbGaP adds to every distributed file and no data dictionary lists, is accepted everywhere as a bare `{dbGaP_Subject_ID}` seed.
- **Fallback.** When the index names no study subject ID (no majority, a tie, no named variables), seeds are checked against a fixed list (`shareid`, `SUBJECT_ID`, `SUBJID`, `Individual_ID`, `sidno`, `New_SUBJID`, `GENEVA_ID`) and **a 5.11 WARNING says so** -- a fallback is not a metadata-verified pass. A cohort with no detail index is an ERROR ("5.8/5.11 DID NOT RUN"), as before.

Measured 2026-10-15 on the committed cache -- the derived study subject ID, tables carrying it, and the strongest other candidate -- correct for all 11 cohorts, none on the fallback:

| Cohort | Release | Subject ID | In tables | Runner-up |
|---|---|---|---|---|
| ARIC | phs000280.v8 | `SUBJECT_ID` | 361 / 368 | `Vers` 91 |
| CARDIA | phs000285.v3 | `Individual_ID` | 320 / 328 | `E09EXDAT` 10 |
| CHS | phs000287.v7 | `Individual_ID` | 56 / 65 | `STDYTIME` 21 |
| COPDGene | phs000179.v7 | `SUBJECT_ID` | 6 / 8 | `SEX` 2 |
| FHS | phs000007.v35 | `shareid` | 565 / 586 | `ffq_val` 25 (`idtype` 283, excluded as a code) |
| HCHS | phs000810.v2 | `SUBJECT_ID` | 3 / 5 | `BODY_SITE` 2 (`SAMPLE_ID` 3, excluded as a sample) |
| JHS | phs000286.v7 | `SUBJECT_ID` | 106 / 114 | `VERS` 37 |
| LTRC | phs001662.v4 | `SUBJECT_ID` | 22 / 27 | `DAYS_SINCE_BASELINE` 19 |
| MESA | phs000209.v13 | `sidno` | 90 / 97 | `race1c` 9 |
| SPIROMICS | phs001119.v1 | `SUBJECT_ID` | 3 / 4 | `CONSENT` 1 |
| WHI | phs000200.v12 | `SUBJID` | 87 / 100 | `ASCSOURCE` 11 |

Seeds the current specs use: the study subject ID everywhere, plus CARDIA `New_SUBJID` (28) and `GENEVA_ID` (2), each in a table without `Individual_ID`. Rejected alternatives: the table's first variable (column order is not recoverable from the cache; by lowest accession it is `IDTYPE` in 75 FHS tables and `SUBJECT_ID` in only 157 of 368 ARIC tables) and the description alone (FHS `idtype` reads "cohort identifier").

Name-based on purpose: shareid and idtype are adjacent accessions in FHS tables, but the distance varies by table. One finding per reason, so a second defect in a block already listed as a known issue is its own finding. Main before #882: 383 blocks, all FHS (255 IDTYPE, 127 idtype, 1 other-table shareid); after #882: 1, FHS afib b0 (IDTYPE phv00001558, held for #883 item 11).

- **Severity**: ERROR

### 5.12 Id Expression Coverage

An `id`, `associated_visit` or `associated_participant` expression the shared enumerator cannot parse (a ternary, `str(...).strip()`, a namespace held in a variable) yields no labels and no seeds, so 1.8, 5.1, 5.2 and 5.11 do not check it. Reported, so the gap is visible: 5.12 is a lost-or-unlinked rule, so a new one is accepted only as a `known_issues.yaml` entry, never as a baseline row (A7). The same pass reports 5.2's entity-fallback findings (see 5.2): every fallback label is judged against its own table's Visit blocks, including a label that another table's Visit block defines.

The value-count index feeds the fallback halves of 5.1 and 5.2 and the observed-code half of 5.12. When it is absent or does not match its manifest record, Phase 5 reports one ERROR per cohort naming all three ("so the fallback-reachability halves of checks 5.1 and 5.2 and the observed-code half of check 5.12 DID NOT RUN"), marked as a check that did not run.

- **Severity**: WARNING

---

## Phase 6: Study-Guide Conformance

**Scripts**: `hv-lint/phase-6/validate_guide_conformance.py` (checks 6.0-6.6), `hv-lint/phase-6/validate_study_profile.py` (check 6.8)
**Dependencies**: PyYAML
**Data**: the study guides (`--guides-dir`, default `<HV root>/study_guide_VT`): every `* Concepts.tsv`, `Codes.tsv` and `manifest.tsv`, read as `study_guide_VT/tools/check_guides.py` reads them (tab-split, no quoting). No network.
**Files read**: the spec files of each cohort, through `_paths.spec_files` (settings-only files left out), as Phase 5.

Phase 6 compares every spec block with the study guides, the authority of record for which code, unit, status class, observation set and output file a concept has (#1025). Every rule is an ERROR. A finding is one per top-level block, rule, slot and offending code or value, however many nested classes of the block write it, so its fingerprint (A7) is the block's identity and a message that quotes the code or value.

**What the guide says.** A code belongs to a concept when it is the concept's `curie` in its `* Concepts.tsv` row, or the `curie` of a `Codes.tsv` row of that concept (every role: observation_type, category, alternates). Only concepts with `lifecycle` `active` count. The **file stem** of a spec (`hdl` for `MESA-ingest/hdl.yaml`) is compared with a concept's `output_file`.

**What a block writes.** Each slot is read from the source linkml-map evaluates (`_derivations.winning_source`), at every depth of nested `class_derivations` (a MeasurementObservationSet's `observations`, a Quantity under `value_quantity`):

- a `value`;
- a `populated_from`'s `value_mappings` targets (a `populated_from` with no `value_mappings` writes the source value, which is not known statically);
- an `expr`: for a concept slot, every quoted CURIE in it (`'MONDO:0005068'`, `"RxCUI:6472"`; a quoted URL is not a CURIE); for `condition_status`, a quoted `HISTORICAL`; for a `unit`, the expression's string results (a bare constant, both branches of a conditional, element `[1]` of each `case()` arm; `None` writes nothing). A unit expression any of whose results is something else is not known statically;
- the `value_if_missing` / `value_if_unmapped` fallbacks.

**Not resolvable statically: skipped, never guessed.** A value Phase 6 cannot read (a concept slot with no quoted code, a unit read from a column), a block whose `observation_type` resolves to no guide concept or to several, a Condition whose concept spans several status classes, and a set member whose set the file name does not identify (6.5) produce no finding. Each is counted under "Skipped, not statically resolvable" in the run summary.

### 6.0 Guide or Spec Not Read

The guide directory, `Codes.tsv`, `manifest.tsv` or every `* Concepts.tsv` is missing or unreadable: one finding per cohort in scope (`<C>-ingest/ | cohort`), "study guide not read, so Phase 6 DID NOT RUN". A spec that does not parse, and a named cohort with no ingest directory, are reported the same way. Each is marked with `_known_issues.mark_unrun`, so no entry can silence it and the run fails at every `--fail-on` level (A7).

- **Severity**: ERROR, a check that did not run

### 6.1 Concept Code Not in the Guide

Every code a block can write into `observation_type`, `condition_concept`, `procedure_concept`, `drug_concept` or `observation_concept`, in any class at any depth, must be a code of an active guide concept. The message names the class, the slot and the code; a code only a retired concept has says so.

- **Includes**: codes the guide holds for the concept under another vocabulary (platelet count, SpO2, mean arterial pressure, and the FVC, FEV1/FVC, PR and QT members of spirometry and pr_qrs_qt sets), and individual drug codes where the guide lists only the class or the ingredient. Each needs a decision: fix the spec, add the code to the guide, or keep the entry with a note.
- **Severity**: ERROR

### 6.2 Code of a Concept of Another Output File

The code is in the guide, but no active concept that has it has `output_file` equal to the spec's file stem. The message names the concepts and their output files. This reads the file the block is in, not its class: a family-history file (`fam_stroke`) writing the stroke concept, or a file named differently from the guide's `output_file` (`spirometry_pre_bd`, `qrs_ekg`), is reported until the guide or the file name agrees.

- **Severity**: ERROR

### 6.3 Unit Is Not the Concept's target_unit

For a MeasurementObservation or SdohObservation whose `observation_type` codes all belong to one active concept with a `target_unit`, every unit its `value_quantity` Quantity can write must equal that `target_unit`, compared as exact strings. Specs write units as UCUM codes, the same spelling as `target_unit`, and BDC-HM's `UnitOfMeasurementEnum` lists no static values in `_generated/bdchm_slots.tsv`, so there is no enum key or meaning to normalise through: `mg/dl` is not `mg/dL`. `Conversions.tsv` is not read: a conversion changes the source value, and the unit written is still the target unit. A block with no `unit` slot is rule 3.16's.

- **Severity**: ERROR

### 6.4 HISTORICAL Status on a Permanent Concept

A Condition whose `condition_concept` codes all belong to concepts with `status_class` `permanent` (as MI and stroke) must not be able to write `HISTORICAL` in `condition_status`: a permanent condition, once present, stays present. One finding per concept code.

- **Severity**: ERROR

### 6.5 Observation-Set Membership

A MeasurementObservationSet is identified by its file stem when the stem is one of the guide's `observation_set` values (`blood_pressure`, `spirometry`, `pr_qrs_qt`): every concept of a set has that set as its `output_file`, and a set block carries no code of its own. Two checks:

- each member MeasurementObservation's code must belong to a concept whose `observation_set` is the set. In a set whose file stem is not a set name (`spirometry_pre_bd`, which 6.2 reports), only a member whose concept has no `observation_set` is reported; any other member is skipped and counted;
- a concept with an `observation_set` must not be written as a top-level MeasurementObservation outside a set.

- **Severity**: ERROR

### 6.6 Guide and HV-Lint Read Different BDC-HM

`study_guide_VT/manifest.tsv`'s `bdchm_ref` must equal `BDCHM_REF` in `hv-lint/phase-2/validate_model_conformance.py`, so rule 2.7 (enum membership, which Phase 6 does not repeat) and the guide's `_generated/bdchm_slots.tsv` read one model. Reported once, on `study_guide_VT/manifest.tsv`, a file outside every cohort: it has no fingerprint and cannot be listed in `known_issues.yaml`, so a mismatch fails every run until both pins move together.

- **Severity**: ERROR

### 6.7 Mechanical Rules from Rules.tsv (planned)

> **Status**: NOT YET IMPLEMENTED

Rules in `Rules.tsv` and cohort clauses in `Cohort Rules.tsv` that can be checked mechanically, such as `may_refer_to_relative`.

### 6.8 Study-Profile Files

A study folder named by its release (`phs######.v#`, A11) may carry two files at its top level: `study-profile-tables.tsv` and `study-profile-visits.tsv`, the study runner's record of the study's tables and visits. For that release the pipeline reads them instead of the study guides' `Cohort Tables.tsv` / `Cohort Visits.tsv` rows, so whatever they hold is read as the study's profile. Either file may be absent, and a folder with neither has nothing to check.

Each file has its guide file's columns, read from the guide's `_schema/columns.tsv` (`--guides-dir`), plus `confirmed` (space-separated names of the row's columns the study runner confirmed), `confirmed_by` and `confirmed_date` in both, and `source_key` (the study's code for the visit, exactly as published: `1.5`, not a number) and `source_decode` (dbGaP's decode of it) in the visits file. Cells are read as the guide checker reads them: tab-split, no quoting, stripped. A row is named in a message by its `table` or `visit_label`, so its fingerprint (A7) does not move when a row is inserted above it.

Refused, each one finding:

- a header that lacks one of those columns, or names a column twice; a row with more cells than the header;
- a row whose `dbgap_version` is not the folder name, or whose `cohort` is blank or is not the folder's cohort: the cohort its release resolves to (`_cohorts.cohort_name`, compared with `_cohorts.same_cohort`), or, for a release no manifest names, the cohort the other rows of both files name;
- a blank `table` (tables) or `visit_label` (visits); a `visit_label` on two rows; a non-blank `source_key` on two rows with the same `home_table` (a bare code is a code of its home table's key column, so the same code under two home tables is two visits; a table stated without its version is the same home as that pht with one; keys compare in canonical form, each `name=value` component stripped and rejoined with `; `, so `A=1;B=2` and `A=1; B=2` are one key);
- an `ordinal` that is not a whole number or decimal (`1`, `1.5`);
- a `confirmed` name that is not a column of the file or whose cell is blank; `confirmed` without `confirmed_by` or `confirmed_date`; a `confirmed_date` that is not an ISO date (`YYYY-MM-DD`);
- a visits `home_table` that is no `table` of the folder's tables file (a table stated without its version matches the same pht with one; two different versions do not), including when the folder has no tables file;
- a profile file anywhere else under a study folder -- in a `<COHORT>-ingest/` folder, or below the top of a `phs######.v#` folder -- where nothing reads it.

The column dictionary's `allowed` values are not applied: they are the guide rows' vocabularies (its `cohort` list, its whole-number `ordinal`), and a profile file is written for a study the guide has not listed. A guide whose `_schema/columns.tsv` defines no `Cohort Tables.tsv` or `Cohort Visits.tsv` columns cannot say what a profile file holds, so each profile file there is a check that did not run (`_known_issues.mark_unrun`); so is a file that is not UTF-8, and a named cohort with no study folder.

- **Severity**: ERROR

---

## CLI Reference

All phase runners accept `--hv-root` to specify an alternate HV repo clone and `--cohort` to filter to a single cohort (default: `all`).

**Phase 1:**
```bash
python hv-lint/phase-1/run_phase1.py \
  --cache-dir hv-lint/dbgap-cache \
  --cohort ARIC \
  --fail-on error
```

`--cache-dir` is optional and passed only to `check_cross_file_pht_consistency.py` (1.8, 1.14), the one Phase 1 component that reads the cache; without it that component uses `hv-lint/dbgap-cache`. `run_all.py` forwards its own `--cache-dir` to Phases 1, 3 and 5 (`--expect-study` to Phase 3 only).

**Phase 2:**
```bash
python hv-lint/phase-2/run_phase2.py \
  --bdchm-ref <ref> \
  --cohort ARIC \
  --fail-on error
```

**Phase 3:**
```bash
python hv-lint/phase-3/run_phase3.py \
  --cache-dir hv-lint/dbgap-cache \
  --cohort ARIC \
  --fail-on error
```

**Phase 5:**
```bash
python hv-lint/phase-5/run_phase5.py \
  --cohort ARIC \
  --fail-on error \
  --cache-dir hv-lint/dbgap-cache
```

**Phase 6:**
```bash
python hv-lint/phase-6/run_phase6.py \
  --cohort ARIC \
  --fail-on error \
  --guides-dir study_guide_VT
```

`--guides-dir` is optional (default `<HV root>/study_guide_VT`). `run_all.py` runs Phase 6 with the default.

### Output Format

- **Terminal**: Human-readable grouped by file, severity-prefixed lines
- **CI**: GitHub Actions `::error file=...` / `::warning file=...` / `::notice file=...` annotations for inline PR feedback
- **Exit code**: 0 if no findings at or above `--fail-on` threshold; 1 otherwise

---

## Backlog / Future Ideas

| Idea | Notes |
|------|-------|
| **Phase 4: Regression Detection** | Compare error counts between `main` and PR branch |
| **Auto-fix suggestions** | Suggest YAML corrections for common error patterns |
| **Config-driven severity** | Per-project or per-cohort severity overrides via config |
| **Rule 2.9: Schema Version Compatibility** | Validate YAML schema version vs deployed BDCHM |
| **Rule 2.13: Range Value Validation** | Validate `range` values against LinkML built-in types |
| **Rule 3.6: Variable Name Cross-Check** | Compare dbGaP variable name against YAML usage context |
| **Rule 3.8: Cross-Cohort Mapping Consistency** | Flag PHVs used differently across cohorts for same concept |
| **Static type checking** | Validate that `populated_from`/`expr`/`value` types match expected slot types |

---

