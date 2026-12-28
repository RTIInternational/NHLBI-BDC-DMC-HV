"""Cohort identity and dbGaP cache resolution for HV-Lint -- one resolver for all phases.

Resolves a ``--cohort`` token to three things:

* **cache key** -- the ``dbgap-cache/<key>.json.gz`` stem, normally the cohort's DECLARED
  release (``phs000280.v8``), so several releases of one study coexist. Legacy cohort-named keys
  and the lower-cased token follow as fallbacks, which is what lets a cohort nobody registered
  still resolve, so onboarding a study needs no edit here.
* **canonical casing** -- the casing its study folder uses. Not cosmetic: the token is joined
  onto a path, so ``COPDGENE-ingest`` resolves on a case-insensitive filesystem and not on CI's
  ubuntu runner.

A study folder is ``<COHORT>-ingest`` (token ``<COHORT>``) or ``phs######.v#`` (token = the
folder name); ``_paths.study_token`` is the one recogniser. An accession folder's name is its
release declaration (:func:`declared_study`), and rules keyed by cohort name reach it through
:func:`cohort_name`.
* **study provenance** -- the ``phs######`` accession and ``v#`` version recorded in
  ``dbgap-cache/manifest.json`` by the two builders, which read it from the
  ``phs######.v#.pht######.v#.`` prefix dbGaP stamps on every ``*.data_dict.xml``.

Provenance matters because a cache payload is a bare ``{phv: pht}`` mapping with no metadata, and
Phase 3 validates spec PHVs against it: a cache built from a superseded release reports PHVs that
exist only in the newer release as absent, which is indistinguishable from a real mapping error.
:func:`study_label` reports it; ``--expect-study`` enforces it.

**Absence is reported, never inferred.** Entries are written only by a builder that read the
source, so nothing here guesses a version from a filename; a cache with no entry reports
``PROVENANCE UNKNOWN`` and fails any pin.

``all`` is derived from the study folders (:func:`ingest_cohorts`) -- the same way the CI
workflow derives it from a PR's changed paths. A cohort with a cache but no study folder is NOT
in ``all``: it has no specs to check, so it can only contribute a failure.
"""

from __future__ import annotations

import datetime as _dt
import gzip
import hashlib
import json
import os
import re
import zlib
from pathlib import Path

MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1

#: Alternative spellings of one cohort. **This is the fetch-manifest filename bridge, not a
#: cache-key bridge** -- it bridged cohort to cache key before artifacts were named by release
#: (``hchs_sol.json.gz``), and that job is gone.
#:
#: What still needs it: HCHS/SOL's ingest directory and its version declaration disagree, and
#: both are outside this module --
#:
#:     priority_variables_transform/HCHS-ingest          -> --cohort HCHS
#:     hv_dataqc/.../manifests/_manifest-hchs_sol.yaml   -> the declared release
#:
#: so :func:`declared_study` cannot find ``HCHS``'s declaration without this. Renaming that
#: manifest would remove the need, but ``update_data.py`` derives its cohort key FROM that
#: filename, and `fetch_dbgap_cache.py` and `validate_ingest_yamls.py` use the same key.
#:
#: Secondary use: :func:`candidate_keys` still offers the alias as a legacy cache key, for a
#: cache built before the release rename.
ALIASES: dict[str, str] = {
    "HCHS": "hchs_sol",
    "HCHS-SOL": "hchs_sol",
    "HCHS_SOL": "hchs_sol",
}

#: dbGaP stamps every FTP data dictionary ``phs######.v#.pht######.v#.<name>.data_dict.xml``.
#: Anchored, so a name merely containing an accession cannot match.
_DATA_DICT_RE = re.compile(r"^(phs\d{6})\.(v\d+)\.(pht\d+)\.(v\d+)\.")


def _squash(text: str) -> str:
    """Fold a token for comparison: lower-case, separators removed (``HCHS-SOL`` -> ``hchssol``).

    Needed because the cache key comes from a source DIRECTORY name and staging trees disagree
    on the separator (``hchs_sol`` vs ``hchs-sol``) for the same study.
    """
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


#: A staging directory may carry the release in its NAME (``aric-v8``, ``fhs-v33``) so several
#: releases can be staged at once. That suffix is not part of the cohort's identity.
_DIR_VERSION_SUFFIX = re.compile(r"[-_]v\d+(?:\.p\d+)?$", re.IGNORECASE)


def _staging_pipeline_cohort(source_cache: Path | str, dir_name: str) -> str | None:
    """The cohort slug the AI-harmonization pipeline recorded for ``dir_name``, or ``None``.

    That pipeline stages dbGaP metadata under ``data/dbgap/<accession>/`` (its `RunOutputs`
    counterpart for the source cache) and writes a SIBLING ``manifest.json`` --
    ``{"entries": {"<accession>": {"cohort": "<slug>", "fetched": ...}}}`` -- recording which
    cohort slug each accession-named directory holds. That is the only place this answer lives:
    a bare accession (``phs000284.v2.p1``) carries no cohort token a regex can recover, unlike
    the legacy ``<cohort>[-_]v#`` staging convention :func:`cohort_from_source_dir` was written
    against.

    Distinct from THIS module's own ``dbgap-cache/manifest.json`` (:func:`read_manifest` /
    :func:`write_manifest_entries`), which lives in the HV clone, is keyed by STUDY RELEASE, and
    is only ever correct here because THIS function fixed what gets written into its ``cohort``
    field in the first place. Returns ``None`` -- never a guess -- when the file is absent,
    unreadable, or silent on this exact directory name, so callers fall back to the name-derived
    rule unchanged.
    """
    path = Path(source_cache) / "manifest.json"
    if not path.is_file():
        return None
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None  # a valid JSON document that is not an object, e.g. `[]`
    entries = data.get("entries")
    entry = entries.get(dir_name) if isinstance(entries, dict) else None
    cohort = entry.get("cohort") if isinstance(entry, dict) else None
    return str(cohort) if cohort else None


def cohort_from_source_dir(name: str, source_cache: Path | str | None = None) -> str:
    """``aric-v8`` -> ``ARIC``; ``hchs-sol`` -> ``HCHS``; ``ltrc`` -> ``LTRC``.

    The cohort a staging directory holds, independent of which release it holds. Recorded in the
    manifest so a lookup by cohort works regardless of how the directory was named -- without it,
    a cache built from ``aric-v8`` records the cohort as ``ARIC-V8`` and no ARIC lookup finds it.

    ``source_cache``, when given, is checked FIRST via :func:`_staging_pipeline_cohort` --
    measured 2026-09-16 against a real ``data/dbgap/phs000284.v2.p1/`` directory: the name-derived
    rule below has no ``-v#``/``_v#`` suffix to strip there (the separator right before the
    version token is ``.``, not ``-``/``_``), so it returned the accession itself, upper-cased,
    as the "cohort" -- silently correct-shaped and wrong, and on a rebuild of an ALREADY-staged
    cohort (COPDGene, staged as ``phs000179.v7.p2/`` the same day) it overwrites a previously
    correct manifest entry rather than merely failing to add one. Falls back to the name-derived
    guess when ``source_cache`` is omitted, the sidecar is absent, or it is silent on this
    directory -- every existing caller and cache stay exactly as before.
    """
    if source_cache is not None:
        mapped = _staging_pipeline_cohort(source_cache, (name or "").strip())
        if mapped:
            return mapped.upper()
    stem = _DIR_VERSION_SUFFIX.sub("", (name or "").strip())
    # Fold the HCHS/SOL spellings onto the ingest stem the HV repo uses.
    if _squash(stem) == _squash("hchs_sol"):
        return "HCHS"
    return stem.upper()


def candidate_keys(
    cohort: str, cache_dir: Path | str | None = None, hv_root: Path | str | None = None
) -> list[str]:
    """Cache keys to try for ``cohort``, best first, without checking existence.

    The DECLARED release comes first: artifacts are named ``<phs######>.<v#>``, so several
    releases of one study coexist and the cohort's declaration is what picks between them.
    Legacy cohort-named keys follow, so caches built before the rename still resolve.
    """
    from _paths import is_accession_token

    token = (cohort or "").strip()
    if is_accession_token(token):
        # An accession folder is linted against exactly its own release: no cohort-named or
        # manifest fallback may stand in for a missing artifact.
        return [token]
    cands: list[str] = []
    # `cache_dir` is passed through because the declaration lives in the real HV clone, which a
    # caller linting a STAGED tree can only reach via the cache path.
    declared = declared_study(token, hv_root, cache_dir)
    if declared:
        cands.append(declared)
    if cache_dir:
        # A manifest entry naming this cohort, but ONLY when it is unambiguous. Artifacts are
        # keyed by release, so a study with two staged releases has two entries carrying the
        # same cohort -- appending both silently picked whichever sorted first, which resolved
        # LTRC to phs001662.v2 against a declared v4. Ambiguity must fail loudly instead.
        matches = [key for key, entry in read_manifest(cache_dir).items()
                   if _squash(entry.get("cohort", "")) == _squash(token)]
        if len(matches) == 1:
            cands.append(matches[0])
    alias = ALIASES.get(token.upper())
    if alias:
        cands.append(alias)
    low = token.lower()
    cands += [low, low.replace("-", "_"), low.replace("_", "-")]
    seen: set[str] = set()
    return [c for c in cands if c and not (c in seen or seen.add(c))]


#: Where each cohort declares the dbGaP release it is harmonized against. This is the
#: authority for "which version should we be linting", and it is the file a version bump edits.
_FETCH_MANIFESTS = ("hv_dataqc", "cache_fetcher", "manifests")

_STUDY_ID_RE = re.compile(r'^\s*study_id:\s*"?(phs\d{6})"?', re.MULTILINE)
_DATA_VERSION_RE = re.compile(r'^\s*data_version:\s*"?(v\d+)', re.MULTILINE)


def _hv_root() -> Path | None:
    try:
        from _paths import find_transform_dir
        return Path(find_transform_dir()).parent
    except Exception:  # noqa: BLE001 -- no checkout to consult
        return None


def _fetch_manifest_dir(
    hv_root: Path | str | None = None, cache_dir: Path | str | None = None
) -> Path | None:
    """``hv_dataqc/cache_fetcher/manifests/`` of the HV clone, or None when none is reachable."""
    # Candidate roots, in order. The CACHE directory matters as much as the transform tree:
    # a caller that lints STAGED output points --hv-root at a temporary tree holding only
    # a study folder, which has no `hv_dataqc/` manifests -- so resolving the root from the
    # transform dir alone made the mandatory release check fail for every staged run, which is
    # how the AI-harmonization pipeline always invokes HV-Lint. The cache directory is in the
    # real clone (`<hv>/hv-lint/dbgap-cache`), so its grandparent gets there.
    roots: list[Path] = []
    for cand in (Path(hv_root) if hv_root else _hv_root(), ):
        if cand is not None:
            roots.append(Path(cand))
    if cache_dir:
        cd = Path(cache_dir).resolve()
        roots.extend(parent for parent in cd.parents if (parent / _FETCH_MANIFESTS[0]).is_dir())
    return next(
        (r.joinpath(*_FETCH_MANIFESTS) for r in roots if r.joinpath(*_FETCH_MANIFESTS).is_dir()),
        None,
    )


def _fetch_manifests(
    hv_root: Path | str | None = None, cache_dir: Path | str | None = None
) -> list[tuple[str, str | None]]:
    """``[(manifest stem, declared release or None)]`` for every fetch manifest, by file name.

    The stem is the name between ``_manifest-`` and ``.yaml`` (``hchs_sol``); the release is
    ``<study_id>.<study version>`` (``phs000810.v2``), or None when either field is absent.
    """
    base = _fetch_manifest_dir(hv_root, cache_dir)
    if base is None:
        return []
    out: list[tuple[str, str | None]] = []
    for path in sorted(base.glob("_manifest-*.yaml")):
        name = path.name[len("_manifest-"):-len(".yaml")]
        text = path.read_text(encoding="utf-8", errors="replace")
        sid = _STUDY_ID_RE.search(text)
        ver = _DATA_VERSION_RE.search(text)
        out.append((name, f"{sid.group(1)}.{ver.group(1)}" if sid and ver else None))
    return out


def declared_study(
    cohort: str, hv_root: Path | str | None = None, cache_dir: Path | str | None = None
) -> str | None:
    """The release ``cohort`` is DECLARED to be harmonized against, e.g. ``phs000280.v8``.

    A ``phs######.v#`` token declares itself: the folder name IS its release, whatever any fetch
    manifest says, so two releases of one study can be linted side by side (``ARIC-ingest/`` on
    the manifest's v8 beside ``phs000280.v9/``). A cohort-named token is read from ``hv_dataqc/cache_fetcher/manifests/_manifest-<cohort>.yaml``
    (`current_version`), which is the file a version bump already edits. ``data_version`` there
    carries the participant set too (``v8.p2``); only the study version is returned, because
    that is what the cache artifacts are keyed by.

    ``None`` means the cohort declares nothing -- which callers must treat as a hard failure
    rather than a default, since "lint against whatever cache happens to be present" is how a
    superseded release goes unnoticed.
    """
    from _paths import is_accession_token

    if is_accession_token(cohort):
        return cohort
    want = _squash(cohort)
    for name, release in _fetch_manifests(hv_root, cache_dir):
        if _squash(name) != want and _squash(ALIASES.get(cohort.upper(), "")) != _squash(name):
            continue
        return release
    return None


#: The ``--cache-dir`` of the run in this process (:func:`set_cache_dir`). The HV root needs no
#: twin: :func:`_hv_root` already reads the run's root through ``_paths`` (``set_hv_root`` /
#: ``HV_ROOT``).
_run_cache_dir: Path | None = None


def set_cache_dir(cache_dir: Path | str | None) -> None:
    """Record the run's ``--cache-dir`` for lookups that take no ``cache_dir`` argument.

    Every phase entry point that parses ``--cache-dir`` calls this before any rule is looked up.
    Rule tables keyed by cohort are read through :func:`for_cohort`, deep inside the checks, and
    on a staged root (no fetch manifests) only the run's cache manifest names the cohort of a
    release the committed cache does not hold; without it the cohort-keyed rules (1.8's FHS
    table-name arm, 1.14, the 1.8/5.8 sub-phase map) silently match nothing.
    """
    global _run_cache_dir
    _run_cache_dir = Path(cache_dir) if cache_dir else None


def cohort_name(
    token: str, hv_root: Path | str | None = None, cache_dir: Path | str | None = None
) -> str:
    """The cohort a study token names, for rules keyed by cohort (``VISIT_EVIDENCE``).

    A cohort-named token is returned unchanged. An accession token resolves through the fetch
    manifest declaring its study (``phs001119.v1`` -> ``spiromics``), then through
    ``dbgap-cache/manifest.json``'s ``cohort`` field for that release; with neither it is
    returned unchanged, so it matches no cohort-keyed rule. Compare the result with
    :func:`same_cohort`, never ``==``: the manifest stem's casing is not the rule table's.
    ``cache_dir`` defaults to the run's (:func:`set_cache_dir`), then the committed cache.
    """
    from _paths import is_accession_token

    if not is_accession_token(token):
        return token
    cache_dir = cache_dir or _run_cache_dir
    study = token.split(".", 1)[0]
    for name, release in _fetch_manifests(hv_root, cache_dir):
        if release and release.split(".", 1)[0] == study:
            return name
    cache = Path(cache_dir) if cache_dir else Path(__file__).resolve().parent / "dbgap-cache"
    entry = read_manifest(cache).get(token)
    if entry and entry.get("cohort"):
        return str(entry["cohort"])
    return token


def same_cohort(a: str, b: str) -> bool:
    """Whether two cohort spellings name one cohort (``COPDGene`` / ``copdgene``,
    ``HCHS`` / ``hchs_sol``)."""
    def _fold(token: str) -> str:
        return _squash(ALIASES.get(token.upper(), token))
    return bool(a) and bool(b) and _fold(a) == _fold(b)


def for_cohort(table, token: str, default=None):
    """``table``'s value for the cohort ``token`` names (:func:`cohort_name`), or ``default``.

    Every rule table keyed by cohort name is read through this, so an accession folder gets the
    same per-cohort rules as the ``<COHORT>-ingest`` folder it replaces.
    """
    if not token:
        return default
    if token in table:
        return table[token]
    name = cohort_name(token)
    return next((v for k, v in table.items() if same_cohort(k, name)), default)


def declaration_file(cohort: str) -> str:
    """The repo-relative path of the fetch manifest that declares ``cohort``'s release.

    For a remediation message only. It applies :data:`ALIASES` exactly as :func:`declared_study`
    does when it looks the file up, so HCHS points at ``_manifest-hchs_sol.yaml`` -- the file that
    exists -- not at a ``_manifest-hchs.yaml`` nobody should create.
    """
    stem = ALIASES.get(cohort.upper(), cohort.lower())
    return "/".join((*_FETCH_MANIFESTS, f"_manifest-{stem}.yaml"))


def cache_key_for(
    cohort: str, cache_dir: Path | str | None = None, hv_root: Path | str | None = None
) -> str:
    """A cohort token -> its cache key (the ``<key>.json.gz`` stem).

    When ``cache_dir`` is given, the first candidate that actually has a cache file wins;
    otherwise the first candidate is returned. See the module docstring for the order.
    """
    cands = candidate_keys(cohort, cache_dir, hv_root)
    if cache_dir:
        base = Path(cache_dir)
        for cand in cands:
            if (base / f"{cand}.json.gz").is_file() or (base / f"{cand}_detail.json.gz").is_file():
                return cand
    return cands[0] if cands else (cohort or "").strip().lower()


def canonical_cohort(cohort: str, transform_dir: Path | str | None = None) -> str:
    """``copdgene`` / ``COPDGENE`` -> ``COPDGene`` -- the token of the study folder it names.

    Matches every study folder (``_paths.study_token``), so ``PHS001119.V1`` -> ``phs001119.v1``
    too. Falls back to the stripped token when no folder matches, so an as-yet-unstaged cohort is
    passed through rather than rejected. The result is stripped on every path: callers compare it
    with ``all`` and turn it into a folder name (``_paths.study_dir_name``), and
    ``cohorts_to_load`` already strips, so a padded `` all`` left unstripped here loads every
    cache and then scans no file.
    """
    cohort = cohort.strip()
    if transform_dir is None:
        try:
            from _paths import find_transform_dir
            transform_dir = find_transform_dir()
        except Exception:  # noqa: BLE001 -- no tree to consult; the token is the best answer
            return cohort
    # Fold through ALIASES as well as squashing, so the spellings that resolve to the right
    # CACHE also resolve to the right DIRECTORY. `candidate_keys` has always accepted
    # `HCHS-SOL`; squashing alone gives `hchssol`, which matches no `HCHS-ingest`, so the token
    # passed through unchanged and the phase managers joined `HCHS-SOL-ingest` onto a path and
    # read nothing. One spelling resolving the cache but not the tree is the worse failure of
    # the two, because the cache load succeeds and only the file scan comes back empty.
    def _fold(token: str) -> str:
        return _squash(ALIASES.get(token.upper(), token))

    want = _fold(cohort)
    for name in ingest_cohorts(transform_dir):
        if _squash(name) == want or _fold(name) == want:
            return name
    return cohort


def cohort_arg(cohort: str, transform_dir: Path | str | None = None) -> str:
    """A ``--cohort`` value normalised for dispatch: ``all`` in any case or padding is ``all``.

    Every other value goes through :func:`canonical_cohort`. Managers forward the result to
    components that compare with exactly ``"all"`` and turn a named cohort into its folder name,
    so ``ALL`` passed through would be read as a cohort named ``ALL``, and an alias as a
    directory.
    """
    token = (cohort or "").strip()
    if token.lower() == "all":
        return "all"
    return canonical_cohort(token, transform_dir)


def cohorts_to_load(
    cohort: str, cache_dir: Path | str, transform_dir: Path | str | None = None
) -> list[tuple[str, str]]:
    """``[(cohort_name, cache_key)]`` for a ``--cohort`` argument. **Never silently empty.**

    A named cohort always yields exactly one pair, so a caller that cannot load it can name the
    cohort and the file it looked for instead of reporting a generic "no indexes found".

    ``all`` means **every study folder** (``<COHORT>-ingest`` or ``phs######.v#``) -- the specs
    are what a lint run checks, so a cohort with none contributes no files and can only
    contribute a failure. The manifest is consulted only when the tree holds no study folder at
    all,
    which keeps a caller that points at something other than a spec tree from resolving to
    nothing. Adding manifest cohorts to a tree that HAS study folders is what let one cache
    artifact for an unregistered study (``phs000284.v2``, staged ahead of its study folder)
    abort the whole enforced Phase 3 gate on the mandatory release check, before a single spec
    file was read.
    """
    token = (cohort or "").strip()
    if token.lower() != "all":
        # Canonicalise to the study folder's spelling whenever a tree is available. The
        # indexes are keyed by the name returned here, while `detect_cohort` keys each FILE by
        # its own directory -- so `--cohort copdgene` keyed the indexes `copdgene` against files
        # keyed `COPDGene`, and every COPDGene file came back "No dbGaP index available for
        # cohort". The phase MANAGERS already canonicalise; this covers a validator invoked
        # directly, which is a documented way to run one. Falls through unchanged when no
        # directory matches, so an unstaged cohort still yields exactly one pair.
        name = canonical_cohort(token, transform_dir) if transform_dir else token
        return [(name, cache_key_for(name, cache_dir))]
    names: list[str] = list(ingest_cohorts(transform_dir)) if transform_dir else []
    if not names:
        for entry in read_manifest(cache_dir).values():
            name = str(entry.get("cohort") or "")
            if name and not any(_squash(name) == _squash(n) for n in names):
                names.append(name)
    return [(n, cache_key_for(n, cache_dir)) for n in sorted(names)]


def study_from_data_dicts(cohort_dir: Path) -> tuple[str | None, str | None, int]:
    """``(accession, version, files_seen)`` read from a source directory's data dictionaries.

    Returns ``(None, None, n)`` when no data dictionary parses, and **refuses to choose** when
    more than one accession/version pair is present: a directory holding ``phs001662.v2.*`` and
    ``phs001662.v4.*`` together has no single answer, and picking the higher number would invent
    a provenance the directory does not have.
    """
    ftp_dir = cohort_dir / "pheno_variable_summaries"
    if not ftp_dir.is_dir():
        return None, None, 0
    pairs: set[tuple[str, str]] = set()
    seen = 0
    for dd in sorted(ftp_dir.glob("*.data_dict.xml")):
        m = _DATA_DICT_RE.match(dd.name)
        if m:
            seen += 1
            pairs.add((m.group(1), m.group(2)))
    if len(pairs) != 1:
        return None, None, seen
    accession, version = next(iter(pairs))
    return accession, version, seen


def release_prefix(cohort_dir: Path) -> str | None:
    """The ``phs######.v#.`` stamp a build of ``cohort_dir`` is keyed by, or ``None``.

    ``None`` means the directory holds no ``*.data_dict.xml`` at all: there is nothing to index
    and nothing is claimed. Data dictionaries that name no single release raise
    :class:`ReleaseUnestablished` instead -- whether none carries a stamp or several releases
    are stamped. There is no fallback name: an artifact keyed by directory carries no release,
    no manifest entry can vouch for it, and Phases 3 and 5 reject it as unverifiable.
    """
    ftp_dir = cohort_dir / "pheno_variable_summaries"
    if not ftp_dir.is_dir() or not any(ftp_dir.glob("*.data_dict.xml")):
        return None
    accession, version, seen = study_from_data_dicts(cohort_dir)
    if accession:
        return f"{accession}.{version}."
    if seen:
        why = (f"its {seen} release-stamped data dictionaries name MORE THAN ONE release, "
               f"and an index over all of them is a union")
    else:
        why = ("none of its data dictionaries carries a phs######.v#. release stamp in its "
               "filename, so no release can be recorded for what they contain")
    raise ReleaseUnestablished(f"{cohort_dir.name}: no single release -- {why}")


def manifest_path(cache_dir: Path | str) -> Path:
    return Path(cache_dir) / MANIFEST_NAME


def read_manifest(cache_dir: Path | str) -> dict[str, dict]:
    """The manifest's ``entries`` map, or ``{}`` when absent or unreadable.

    Unreadable is deliberately the same as absent: a corrupt manifest must degrade to "provenance
    unknown" (which callers report loudly) rather than abort a lint run that can still check
    everything else.
    """
    path = manifest_path(cache_dir)
    if not path.is_file():
        return {}
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}  # a valid JSON document that is not an object, e.g. `[]`
    entries = data.get("entries")
    if not isinstance(entries, dict):
        return {}
    # Each VALUE must be a mapping too, not just the container. Callers do `entry.get(...)`,
    # so a hand-edited manifest holding a null or a bare string raises AttributeError and
    # aborts the lint run -- the opposite of the degradation this function promises above.
    return {key: entry for key, entry in entries.items() if isinstance(entry, dict)}


class ManifestUnreadable(RuntimeError):
    """``manifest.json`` exists but is not a manifest, so it cannot be merged into safely."""


class DataDictUnreadable(RuntimeError):
    """A ``*.data_dict.xml`` selected for a build could not be parsed as a dbGaP data table.

    Builders raise it instead of skipping the file: a skipped table yields an index that lacks
    it while the manifest records a valid digest for that thinner index, so the loss is
    invisible to every consumer. Callers abort the build and publish nothing.
    """


class ReleaseUnestablished(DataDictUnreadable):
    """A source directory's data dictionaries name no single ``phs######.v#`` release.

    A subclass so that every caller already aborting on an unreadable dictionary aborts here
    too, publishing nothing: the alternative was an artifact named by directory with no
    provenance, which the build reported as success and lint later rejected.
    """


def read_manifest_for_update(cache_dir: Path | str) -> dict[str, dict]:
    """The manifest's ``entries`` for a WRITER: ``{}`` only when the file is absent.

    :func:`read_manifest` degrades an unreadable file to ``{}`` for readers; a writer that did
    the same would replace every other release's provenance with the entries it was given.
    Raises :class:`ManifestUnreadable` instead, naming the file.
    """
    path = manifest_path(cache_dir)
    if not path.exists():
        return {}
    remedy = (f"Refusing to merge into {path}: merging into an empty manifest would drop every "
              f"other release's provenance. Restore the file (it is committed in the HV repo), "
              f"or move it aside and rebuild every cohort's index.")
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise ManifestUnreadable(f"{path.name} is unreadable ({exc}). {remedy}") from exc
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        raise ManifestUnreadable(
            f"{path.name} is not a manifest (expected an object with an 'entries' object). "
            f"{remedy}")
    bad = sorted(str(key) for key, entry in entries.items() if not isinstance(entry, dict))
    if bad:
        raise ManifestUnreadable(
            f"{path.name} has non-object entries for {', '.join(bad)}. {remedy}")
    return dict(entries)


def write_manifest_entries(cache_dir: Path | str, entries: dict[str, dict]) -> Path:
    """Merge ``entries`` into the manifest and write it atomically, returning the path.

    Merges rather than replaces so building one cohort's index does not erase the provenance of
    the others -- the builders are routinely run over a source cache holding a subset. Raises
    :class:`ManifestUnreadable`, leaving the file untouched, when the existing manifest cannot be
    read.
    """
    path = manifest_path(cache_dir)
    merged = read_manifest_for_update(cache_dir)
    # Field-wise, not entry-wise: `build_phv_index.py` and `build_phv_detail_index.py` write the
    # same fields today, but a field one writer sets and the next does not must survive.
    for key, entry in entries.items():
        merged[key] = merge_entry(merged.get(key), entry)
    payload = {
        "manifest_version": MANIFEST_VERSION,
        "updated": _dt.datetime.now(tz=_dt.UTC).date().isoformat(),
        "entries": dict(sorted(merged.items())),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    # Temp file in the same directory + os.replace: an interrupted write leaves the old manifest,
    # never a truncated one that every later writer would then refuse.
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, sort_keys=False)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def manifest_entry(cache_dir: Path | str, cache_key: str) -> dict | None:
    """One cache key's provenance entry, or ``None`` when it has none."""
    return read_manifest(cache_dir).get(cache_key)


#: The manifest field holding one record per cache artifact: ``{"<file name>": {"sha256", "phvs",
#: "phts"}}``. The study/version fields are LABELS -- a file copied over another release's name
#: keeps the label and changes the content -- so the release check is only as strong as this.
ARTIFACTS_FIELD = "artifacts"


class CacheIntegrityError(RuntimeError):
    """A cache artifact's bytes or counts do not match its manifest record, or it has none."""


def artifact_counts(payload: object) -> dict[str, int]:
    """``{"phvs", "phts"}`` for any cache artifact, whatever its shape.

    Keys are counted by prefix, so one rule covers the PHV index (``{phv: pht}``), the detail and
    value-count indexes (``{phv: {..., "pht"}}``) and the table-name index (``{pht: {...}}``). A
    PHV-keyed artifact's PHTs are the distinct tables its records name.
    """
    if not isinstance(payload, dict):
        return {"phvs": 0, "phts": 0}
    phvs = [k for k in payload if str(k).startswith("phv")]
    phts = {str(k) for k in payload if str(k).startswith("pht")}
    for key in phvs:
        value = payload[key]
        pht = value if isinstance(value, str) else (
            value.get("pht") if isinstance(value, dict) else None)
        if pht:
            phts.add(str(pht))
    return {"phvs": len(phvs), "phts": len(phts)}


def _decode_artifact(path: Path, data: bytes) -> object:
    raw = gzip.decompress(data) if path.name.endswith(".gz") else data
    return json.loads(raw.decode("utf-8"))


def artifact_record(path: Path | str) -> dict:
    """The manifest record for one artifact on disk: its sha256 and its PHV/PHT counts."""
    path = Path(path)
    data = path.read_bytes()
    return {"sha256": hashlib.sha256(data).hexdigest(),
            **artifact_counts(_decode_artifact(path, data))}


def rebuild_command(cache_dir: Path | str, cache_key: str) -> str:
    """The command that rebuilds ``cache_key``'s artifacts and re-records their digests."""
    entry = manifest_entry(cache_dir, cache_key) or {}
    cohort = str(entry.get("cohort") or "")
    target = ALIASES.get(cohort.upper(), cohort.lower()) if cohort else "<cohort>"
    return f"python hv-lint/update_data.py --build-only --cohort {target}"


def load_cache_artifact(cache_dir: Path | str, cache_key: str, suffix: str = "") -> object:
    """Read ``<cache_key><suffix>.json.gz`` (or ``.json``) and verify it against the manifest.

    **Every cache read goes through here.** Raises :class:`FileNotFoundError` when neither file
    exists and :class:`CacheIntegrityError` -- fail closed -- when the manifest records no entry,
    no record for this file, a sha256 or PHV/PHT count that differs from what is on disk, or
    a file that cannot be read or decoded (truncated, not gzip, not JSON).
    The bytes hashed are the bytes parsed and returned, never a second read.
    """
    base = Path(cache_dir)
    path = base / f"{cache_key}{suffix}.json.gz"
    if not path.is_file():
        path = base / f"{cache_key}{suffix}.json"
        if not path.is_file():
            raise FileNotFoundError(
                f"no cache artifact '{cache_key}{suffix}.json.gz' (or .json) in {base}")
    # `update_data.py` builds only the PHV and detail indexes; the value-count and table-name
    # indexes have their own builder, so their remedy must name it.
    remedy = "Rebuild it with: " + (
        stats_rebuild_command(cache_key, tables=suffix == "_tables")
        if suffix in ("_stats", "_tables") else rebuild_command(base, cache_key))
    # A truncated, non-gzip or non-JSON file is an integrity failure like a digest mismatch:
    # every phase catches CacheIntegrityError and reports it, while a raw decode error escapes
    # as a traceback. ValueError covers JSONDecodeError and UnicodeDecodeError; OSError covers
    # BadGzipFile and the read itself.
    try:
        data = path.read_bytes()
        payload = _decode_artifact(path, data)
    except (OSError, EOFError, zlib.error, ValueError) as exc:
        raise CacheIntegrityError(
            f"{path.name} cannot be read as a cache artifact ({type(exc).__name__}: {exc}), "
            f"so it cannot be verified against release {cache_key}. {remedy}") from exc
    entry = manifest_entry(base, cache_key)
    if not entry:
        raise CacheIntegrityError(
            f"cache '{cache_key}' has no recorded study provenance, so {path.name} cannot be "
            f"verified. {remedy}")
    records = entry.get(ARTIFACTS_FIELD)
    record = records.get(path.name) if isinstance(records, dict) else None
    if not isinstance(record, dict):
        raise CacheIntegrityError(
            f"{path.name} has no sha256/count record in {MANIFEST_NAME}, so its content cannot "
            f"be verified against release {cache_key}. {remedy}")
    problems: list[str] = []
    digest = hashlib.sha256(data).hexdigest()
    if record.get("sha256") != digest:
        problems.append(f"sha256 {digest[:12]}... on disk, {str(record.get('sha256'))[:12]}... "
                        f"recorded")
    for field_name, got in artifact_counts(payload).items():
        if record.get(field_name) != got:
            problems.append(f"{got:,} {field_name.upper()} on disk, "
                            f"{record.get(field_name)} recorded")
    if problems:
        raise CacheIntegrityError(
            f"{path.name} does not match its {MANIFEST_NAME} record ({'; '.join(problems)}) -- "
            f"it is not the artifact built for release {cache_key}. {remedy}")
    return payload


def merge_entry(old: dict | None, new: dict) -> dict:
    """``new`` laid over ``old`` field-wise, with the per-artifact records merged by file.

    Each builder records only the artifact it wrote, so a plain ``dict.update`` would let the
    second builder of a cohort erase the first one's record.
    """
    combined = dict(old or {})
    artifacts = dict(combined.get(ARTIFACTS_FIELD) or {})
    artifacts.update(new.get(ARTIFACTS_FIELD) or {})
    combined.update(new)
    if artifacts:
        combined[ARTIFACTS_FIELD] = dict(sorted(artifacts.items()))
    return combined


def study_label(cache_dir: Path | str, cache_key: str) -> str:
    """A short provenance string for a log line -- the accession+version, or a loud UNKNOWN.

    Callers print this next to the PHV count so a reader can tell what the counts were validated
    against. ``PROVENANCE UNKNOWN`` is not padding: it means the cache predates the manifest and
    nothing records its study version, so a version-specific finding from it cannot be trusted.
    """
    entry = manifest_entry(cache_dir, cache_key)
    if not entry:
        return "PROVENANCE UNKNOWN -- rebuild with build_phv_index.py to record phs#+version"
    study = entry.get("study") or "phs?"
    version = entry.get("study_version") or "v?"
    built = entry.get("built")
    return f"{study}.{version}" + (f", built {built}" if built else "")


EXPECT_STUDY_NEEDS_ONE_COHORT = (
    "--expect-study needs one named --cohort: it pins ONE release, and under --cohort all it "
    "would be compared with every cohort's cache. Name the cohort it is for (e.g. --cohort ARIC "
    "--expect-study phs000280.v8)."
)


def reject_expect_study_for_all(parser, args) -> None:
    """``parser.error`` (exit 2) when ``--expect-study`` is combined with ``--cohort all``.

    Every entry point that accepts ``--expect-study`` calls this right after parsing, so the
    combination is refused before any cache is read.
    """
    if getattr(args, "expect_study", None) and str(args.cohort).strip().lower() == "all":
        parser.error(EXPECT_STUDY_NEEDS_ONE_COHORT)


def study_mismatch(cache_dir: Path | str, cache_key: str, expect: str) -> str | None:
    """A message when the cache's recorded study does not match ``expect``, else ``None``.

    ``expect`` accepts ``phs001662`` or ``phs001662.v4``; a bare accession ignores the version.
    An UNRECORDED provenance is a mismatch, not a pass -- pinning a version against a cache that
    cannot say which version it holds is exactly the case the pin exists to catch.
    """
    want = (expect or "").strip()
    if not want:
        return None
    entry = manifest_entry(cache_dir, cache_key)
    if not entry:
        return (f"cache '{cache_key}' has no recorded study provenance, so release "
                f"{want} cannot be verified; rebuild it with build_phv_index.py")
    got_study = str(entry.get("study") or "")
    got_full = f"{got_study}.{entry.get('study_version') or ''}".rstrip(".")
    got = got_study if "." not in want else got_full
    if got != want:
        return f"cache '{cache_key}' was built from {got_full or 'an unrecorded study'}, not {want}"
    return None


def release_check_error(cohort: str, cache_dir: Path | str, cache_key: str,
                        expect_study: str | None = None) -> str | None:
    """The Phase 3 release check's ERROR line for one cohort's cache, or ``None`` when it passes.

    ``expect_study`` overrides the cohort's declaration; a cohort that declares nothing fails,
    because linting against whichever cache is present is how a superseded release goes unseen.
    """
    expected = expect_study or declared_study(cohort, cache_dir=cache_dir)
    if not expected:
        return (f"ERROR: cohort '{cohort}' declares no dbGaP release, so the cache cannot be "
                f"checked. Add hv_dataqc/cache_fetcher/manifests/_manifest-<cohort>.yaml with "
                f"current_version.study_id and data_version. (--expect-study phs######.v# "
                f"overrides it for a one-off Phase 3 run on one named --cohort; Phase 5 has no "
                f"override and still fails.)")
    mismatch = study_mismatch(cache_dir, cache_key, expected)
    if mismatch:
        source = "--expect-study" if expect_study else "declared release"
        return f"ERROR: study version check ({source} {expected}): {mismatch}"
    return None


def discover_cache_keys(cache_dir: Path | str) -> list[str]:
    """Every cache key present in ``cache_dir``, from the ``*.json.gz`` files themselves.

    Detail, value-count and table-name indexes (``<key>_detail.json.gz``,
    ``<key>_stats.json.gz``, ``<key>_tables.json.gz``) are folded onto their base key, so a
    release with several files appears once.
    """
    keys: set[str] = set()
    for path in Path(cache_dir).glob("*.json.gz"):
        stem = path.name[: -len(".json.gz")]
        for suffix in ("_detail", "_stats", "_tables"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        keys.add(stem)
    return sorted(keys)


def ingest_cohorts(transform_dir: Path | str) -> list[str]:
    """The token of every study folder (``ARIC-ingest`` -> ``ARIC``, ``phs001119.v1`` -> itself).

    This is the set CI derives from a PR's changed paths (``changed_cohorts.py``), computed the
    same way from the tree instead of from a diff, so ``--cohort all`` can cover a cohort nobody
    has added to a list.
    """
    from _paths import study_dirs

    return sorted(study_dirs(transform_dir))


def stats_rebuild_command(cache_key: str, tables: bool = False) -> str:
    """The command that rebuilds ``<cache_key>_stats.json.gz`` (or ``_tables`` with ``tables``).

    ``--source-dir`` is required in practice: the hv-lint cache holds no var_report or data_dict
    files, so the builder's default source directory does not exist. Every refusal that names
    the builder prints this, so none names a command that cannot run.
    """
    kind = "data_dict" if tables else "var_report"
    flag = " --tables" if tables else ""
    return (f"python hv-lint/build_phv_stats_index.py{flag} --cohort {cache_key} "
            f"--source-dir <dir of the release's *.{kind}.xml> --study-prefix {cache_key}.")


def load_table_names(cache_dir: Path | str, cache_key: str) -> dict[str, dict[str, str]]:
    """``{pht: {"name", "description"}}`` from ``<cache_key>_tables.json.gz``; ``{}`` when absent.

    Built by ``build_phv_stats_index.py --tables`` from the release's data dictionaries (the
    short name in each filename and the table's own description). FHS's and MESA's are
    committed: rule 1.8 reads FHS's ``ex<cohort>_<exam>s`` names, rule 1.14 MESA's ``ExamN``.
    Raises :class:`CacheIntegrityError` when the file does not match its manifest record.
    """
    try:
        payload = load_cache_artifact(cache_dir, cache_key, "_tables")
    except FileNotFoundError:
        return {}
    return dict(payload) if isinstance(payload, dict) else {}
