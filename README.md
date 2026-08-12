<div align="center">

# WikiCitationFixer

Modular pipeline that expands, formats, and cleans CS1/CS2 citations in Wikipedia wikitext.

[![CI](https://github.com/Wolren/WikiCitationFixer/actions/workflows/ci.yml/badge.svg)](https://github.com/Wolren/WikiCitationFixer/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue)](https://www.python.org)
[![License](https://img.shields.io/github/license/Wolren/WikiCitationFixer)](LICENSE)
[![Issues](https://img.shields.io/github/issues/Wolren/WikiCitationFixer)](https://github.com/Wolren/WikiCitationFixer/issues)
[![Code size](https://img.shields.io/github/languages/code-size/Wolren/WikiCitationFixer)](https://github.com/Wolren/WikiCitationFixer)
[![Last commit](https://img.shields.io/github/last-commit/Wolren/WikiCitationFixer)](https://github.com/Wolren/WikiCitationFixer/commits/master)
[![Code style](https://img.shields.io/badge/code%20style-ruff-000000)](https://docs.astral.sh/ruff/)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20Wolren-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/wolren)

</div>

Wikipedia citations drift: DOIs point at dead pages, authors use initials instead of full names, dates break the Month Year convention, identifiers go missing. WikiCitationFixer is a modular pipeline that repairs CS1/CS2 templates (`cite journal`, `cite web`, `cite book`, `citation`, and others) in a wikitext file, backed by CrossRef, PubMed, OpenAlex, and the rest of the scholarly metadata ecosystem.

> **You are responsible for your edits.** This tool supports your work, it does not replace your judgment. Review the diff before publishing anything to Wikipedia.

## How it works

```mermaid
graph LR
    A[from.txt] --> B[Parse CS1/CS2 templates]
    B --> C[Module pipeline<br>expand, authors, dates, ids, spacing, archive]
    C --> D[Parallel workers<br>rate-limited API clients]
    D --> E[Write to.txt]
    E --> F[Optional post-passes<br>--sfn, --ref-names]
```

The input is a Wikipedia wikitext fragment containing CS1/CS2 templates. Each citation is processed by the selected modules in order, with parallel workers, thread-safe rate limiting, and a disk cache for API responses. The output is the same text with citations modified in place.

## Modules

| Module | Runs by default | What it does |
|--------|:---------:|------|
| expand | yes | Fills missing title, journal, volume, issue, pages, date, publisher from DOI (CrossRef, Europe PMC), arXiv ID, or ISBN (Open Library). |
| authors | yes | Converts between vauthors (Vancouver) and last=/first= (normal) format. Direction via `--author-style`. |
| dates | yes | Normalizes dates to Wikipedia Month Year or Day Month Year format, preserving day info. |
| ids | yes | Adds PMID, PMC, ISSN, S2CID, QID and `doi-access=free` from a DOI via CrossRef, NCBI, Semantic Scholar, OpenAlex. |
| spacing | yes | Normalizes pipe and equals spacing (`\|param = value`). |
| archive | yes | Adds archive-url and archive-date via Wayback Machine. Probes URL liveness; detects deprecated archive services (WebCite, Wikiwix). |
| sort | no | Reorders parameters to Wikipedia standard order. |
| cleanup | no | Fixes CS1/CS2 maintenance issues: work/journal dedup, year/date conflicts, missing or placeholder titles, deprecated params, ISBN validation, empty values, param typos, and more. |
| dedup | no | Warns when two citations share the same DOI or PMID. |

Select modules explicitly with `--modules`, or add/remove them with `--sort`, `--cleanup`, `--dedup`, and `--no-MODULE`.

## Installation

```bash
pip install .
```

Optional extras:

```bash
pip install .[server]   # Flask HTTP API (wikifix.server)
pip install .[dev]      # pytest, ruff, mypy for development
```

Requires Python 3.10+.

## Quick start

```bash
python -m wikifix -i from.txt -o to.txt
python -m wikifix -i article.txt -o article_fixed.txt --diff
python -m wikifix --modules expand,dates,spacing -i article.txt -o out.txt
python -m wikifix --enrich -i article.txt -o out.txt
python -m wikifix --sfn -i article.txt -o out.txt
```

`--diff` prints a unified diff of every change, so you can review exactly what the pipeline did.

## Options

### Pipeline control

| Flag | Default | Description |
|------|---------|-------------|
| `-m, --modules` | expand,authors,dates,ids,spacing,archive | Comma-separated module list |
| `--bare` | off | Start with no default modules; add each explicitly |
| `--sort` | off | Add the sort module |
| `--cleanup` | off | Add the cleanup module |
| `--dedup` | off | Add the dedup module |
| `--enrich` | off | Add cleanup and dedup, enable `--refresh-authors` and `--ref-names`, drop ISSN from the fetch list |
| `--sfn` | off | Convert inline `<ref>{{cite...}}</ref>` to `{{sfn}}` short footnotes after processing |
| `--list-modules` | - | List available modules and exit |
| `--no-MODULE` | off | Exclude a module (e.g. `--no-spacing`, `--no-cleanup`) |

### Author and style

| Flag | Default | Description |
|------|---------|-------------|
| `--author-style` | normal | `normal` (vauthors to last/first) or `vancouver` (last/first to vauthors) |
| `--refresh-authors` | off | Fetch full given names from CrossRef, OpenAlex, DataCite, PubMed (requires DOI) |
| `--max-authors` | 6 | Maximum authors before truncating with et al (0 = unlimited) |
| `--spacing-style` | standard | `standard` (`\| param = value`), `compact` (`\|param=value`), or `wide` |
| `--skip-org-authors` | off | Skip organization authors when converting to vauthors |
| `--no-upgrade-https` | off | Disable http to https upgrade for known HTTPS-capable domains |
| `--sfn-page-conflict` | rp | SFN page conflict resolution: `rp` (rp pages win), `both` (merge), `cite` (cite wins) |

### ID enrichment

| Flag | Default | Description |
|------|---------|-------------|
| `--ids` | issn,pmid,pmc,s2cid,qid | Comma-separated identifiers to fetch |
| `--strip-issn` | off | Remove ISSN when DOI is present (redundant identifier) |

### Archive

| Flag | Default | Description |
|------|---------|-------------|
| `--force-archive` | off | Archive all citation types, not just cite web/news |
| `--create-archive` | off | Submit unarchived URLs to Wayback Machine to create new snapshots |

### Mode

| Flag | Default | Description |
|------|---------|-------------|
| `-f, --force` | off | Force-refresh: re-fetch metadata and all identifiers |
| `--ref-names` | off | Auto-generate ref names from first author surname + year |

### Input and output

| Flag | Default | Description |
|------|---------|-------------|
| `-i, --input` | from.txt | Input wikitext file |
| `-o, --output` | to.txt | Output file |
| `--diff` | off | Print a unified diff of all changes |

### Caching

| Flag | Default | Description |
|------|---------|-------------|
| `--cache-dir` | - | Directory for the API response cache (or `WIKIFIX_CACHE_DIR`) |
| `--no-cache` | off | Disable API response caching |
| `--clear-cache` | off | Wipe the API response disk cache and exit |

### Miscellaneous

| Flag | Default | Description |
|------|---------|-------------|
| `-w, --workers` | 4 | Number of parallel workers for citation processing |
| `-e, --env` | - | Load a .env file with API keys for higher rate limits |
| `--verbose` | off | Debug logging output |
| `--quiet` | off | Suppress logging except errors |
| `--version` | - | Show version and exit |

## SFN conversion

`--sfn` converts inline `<ref>{{cite ...}}</ref>{{rp|p=X}}` patterns into `{{sfn|Surname|Year|p=X}}` short footnotes and collects the full citations in a Sources section:

- Handles the rp family: `{{rp}}`, `{{Reference page}}`, `{{sup}}`, and `:42` colon markers
- Reads page params: p/page/pp/pages/loc/at plus bare numbers
- Existing `{{sfn}}` templates are never duplicated
- Verbatim regions (comments, `<nowiki>`) are never touched
- Citations without a year are never converted (an sfn without a year cannot resolve)
- Page conflicts resolve per `--sfn-page-conflict`: rp pages win by default

## HTTP API

The Flask server exposes the pipeline over HTTP:

```bash
pip install .[server]
python -m wikifix.server
```

`POST /fix` accepts JSON with `text` plus any pipeline options (`modules`, `force`, `ids`, `author_style`, ...) and returns `{"original", "fixed", "diff", "version"}`. `GET /health` reports status and version.

Environment variables: `WIKIFIX_HOST` (default 127.0.0.1), `WIKIFIX_PORT` (default 8000), `WIKIFIX_DEBUG`, and `WIKIFIX_API_KEY` (when set, requests must send `X-API-Key`).

## Python API

```python
from wikifix import ApiConfig, CitationPipeline, Mode

config = ApiConfig(
    user_agent="MyTool/1.0",
    ncbi_delay=0.34,  # NCBI limit without a key
    crossref_delay=0.05,  # CrossRef polite pool
)

pipeline = CitationPipeline(
    modules=[...],
    mode=Mode.INCREMENTAL,
    api_config=config,
    author_style="normal",
    refresh_authors=False,
    max_authors=6,
    ids_to_fetch=["issn", "pmid", "pmc", "s2cid", "qid"],
)
```

`ApiConfig` holds per-service rate-limit delays, API keys, and cache settings. `ApiConfig.from_env(path)` loads a .env file, applying the same defaults as the CLI. `CitationPipeline.process_file(input_path, output_path)` runs the module chain over a wikitext file.

## API sources

| Source | Used for | Auth required |
|--------|----------|:-------------:|
| CrossRef | DOI metadata, authors, ISSN, OA status | no |
| NCBI E-utilities | DOI to PMID, authors | no |
| NCBI PMC ID Converter | PMID to PMC | no |
| Europe PMC | DOI/PMID full metadata | no |
| OpenAlex | DOI to authors (full names), DOI to Wikidata QID | no |
| DataCite | DOI to authors (full names) | no |
| Semantic Scholar | DOI to S2CID | no |
| arXiv API | arXiv ID to metadata | no |
| Open Library | ISBN to book metadata | no |
| Unpaywall | Open Access URL lookup by DOI | email |
| Wayback Machine | URL to archive snapshot | no |

All API calls are rate-limited with configurable delays. No API keys required; Unpaywall needs a contact email (see below).

## API keys (optional)

Providing API keys unlocks higher rate limits for faster processing:

| Key | Variable | Without | With |
|-----|----------|:-------:|:----:|
| [NCBI](https://ncbi.nlm.nih.gov/account/) | `NCBI_API_KEY` | 3 req/s | 10 req/s |
| [Semantic Scholar](https://api.semanticscholar.org/) | `SEMANTIC_SCHOLAR_API_KEY` | ~1 req/s | 10 req/s |
| [CrossRef](https://github.com/CrossRef/rest-api-doc#good-manners) | `CROSSREF_EMAIL` | shared pool | polite pool |

`CROSSREF_EMAIL` also enables the Unpaywall OA lookup, which requires a real contact email per its terms of service.

Create a `.env` file (copy from `.env.example`) and load it with `--env`:

```bash
python -m wikifix --env .env
python -m wikifix --env .env --force
```

## Caching

API responses are cached on disk with a 7-day TTL by default, so repeat runs over the same text cost no API calls. Control it with `--cache-dir`, `--no-cache`, `--clear-cache`, or the `WIKIFIX_CACHE_DIR` environment variable.

## Limitations

- Expansion is DOI-driven: a citation without a DOI, PMID, arXiv ID, or ISBN cannot be enriched with metadata.
- Without API keys, rate limits are low (NCBI 3 req/s, Semantic Scholar ~1 req/s); large files process slowly.
- The pipeline edits a local file. It does not connect to Wikipedia, submit edits, or replace the judgment of the editor using it.
- SFN conversion only handles inline citations that carry a year; yearless citations stay inline.
- The archive module depends on the Wayback Machine being reachable and holding a snapshot; `--create-archive` submits new URLs and can be slow.

## Tech stack

| Tool | Purpose |
|------|---------|
| Python 3.10+ | Runtime |
| requests | API clients |
| diskcache | API response caching |
| Flask (optional) | HTTP API server |
| pytest | Test suite |
| ruff | Linting and formatting |
| mypy (strict) | Static type checking |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for issue and pull request guidelines, code style, and the module development model.

## License

MIT
