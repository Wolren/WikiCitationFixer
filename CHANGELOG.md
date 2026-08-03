# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [3.0.0] - 2026-07-20

### Added

- Modular pipeline architecture with 9 modules: expand, authors, dates, ids,
  spacing, sort, cleanup, dedup, archive
- Author style conversion: Vancouver to normal (last/first) and vice versa
- Author full-name enrichment via CrossRef, OpenAlex, DataCite, PubMed
- Date normalization to Wikipedia Month Year / Day Month Year format
- ID enrichment: PMID, PMC, ISSN, DOI, S2CID, Wikidata QID
- Parameter spacing & sorting to Wikipedia standard order
- CS1/CS2 maintenance cleanup (work/journal dedup, year/date conflicts,
  deprecated params, ISBN validation, empty value removal)
- Duplicate citation detection (by DOI or PMID)
- Wayback Machine archive-url/archive-date injection with snapshot creation
- Ref-name auto-generation from first author surname + year
- SFN (short footnote) conversion from inline citations
- Incremental and force-refresh operating modes
- Parallel citation processing with configurable worker count
- Thread-safe API rate limiting with per-service delays
- Disk-based API response caching with TTL

### Fixed

- Wayback Machine archive URLs now use HTTPS instead of HTTP
- Hardcoded Python interpreter path in proselint checker replaced with
  `sys.executable`

### Infrastructure

- ruff linting + formatting in CI
- mypy strict mode type checking in CI
- pre-commit hooks for ruff, mypy, trailing-whitespace
- `.editorconfig` for cross-editor consistency
- `.env.example` with documented API key variables
- CONTRIBUTING.md with development guide
