# Release Readiness Audit: WikiCitationFixer v3.0.0

Audit date: 20 Jul 2026
Tests: 519 pass, 2 skip (36s)
Ruff: clean (0 findings)
Mypy: configured (strict mode)
Git: 1 modified file (wayback.py HTTP→HTTPS fix)

---

## Summary

**Near release-ready.** This project is in excellent shape compared to most
Python tools at this maturity level. The architecture is clean, the tests
are comprehensive, and the developer tooling (pre-commit, CI, mypy, ruff)
is all wired up.

Three categories of issues remain:

---

## P0 — Must Fix Before Release

### 1. No CHANGELOG.md
v3.0.0 has no changelog. Anyone using the library has to read git log or
the README to know what's new. Add a CHANGELOG.md with Keep a Changelog
format covering the v3.0.0 changes.

### 2. Stale `build/` directory committed
`build/lib/` has old build artifacts. These should be in `.gitignore`
and cleaned up. It's already listed in `.gitignore` but was committed
before the pattern was added.

### 3. Runtime cache DBs in git
`cache.db` and `test_cache/cache.db` at the repo root are runtime data
files that got committed. Should be removed from git history and added
to `.gitignore` (they are listed — but already tracked).

### 4. Cache/build directories committed
`.mypy_cache/`, `.pytest_cache/`, `.ruff_cache/` are in the repo.
These are environment-specific caches that don't belong in version
control. Already in `.gitignore` but tracked.

### 5. `.coverage` file committed
Coverage DBs are runtime artifacts. Listed in `.gitignore` but tracked.

**Fix for 2-5:** `git rm -r --cached build/ cache.db test_cache/ .mypy_cache/ .pytest_cache/ .ruff_cache/ .coverage` then commit.

### 6. README says "no longer maintained"
The deprecation banner at the top contradicts preparing a release.
Either remove it (if releasing v3) or update it with the release
status.

---

## P1 — Should Fix Before Release

### 7. `from.txt` and `to.txt` in repo root
Sample/working files checked in. These are the default I/O paths for the
CLI. Either add them to `.gitignore` and `git rm` them, or use a `samples/`
directory with clearer names.

### 8. README references `requirements.txt` that doesn't exist
Quick Start says `pip install -r requirements.txt` but the project
uses pyproject.toml. Should be:
```
pip install -e .
```

### 9. Pre-commit ruff version is stale
`.pre-commit-config.yaml` pins `ruff v0.5.7` (ruff-format was still
experimental). Current ruff is 0.15.x. Run `pre-commit autoupdate`
to pick up the latest rules and bug fixes.

### 10. `archive/` directory is checked in with old scripts
Contains historical wikipharm scripts and an old browser extension.
These are 3+ years old and add noise. Consider moving to a dedicated
`docs/history/` or removing.

### 11. `tests/_test_therians.py` exists
Ignored via `.gitignore` (listed) but if the file still exists on
disk, consider removing it — it's not part of the test suite.

---

## P2 — Polish

### 12. `pipeline.py` is 636 lines
CitationPipeline class is the largest file. It handles both the
parallel processing orchestration and the ref-name generation logic.
Consider extracting the ref-name logic into a module.

### 13. No standalone migration guide from v2 → v3
If this is a breaking change, users upgrading from v2 need a migration
note.

### 14. CI badge uses master branch but repo is `main`
README CI badge likely links to `master` — verify against the actual
default branch.

### 15. Server module depends on `flask` and `flask-cors` as optional
Good pattern — `wikifix[server]` install extra. But the server lives
in the same namespace and imports at module level with a try/except
that raises `ImportError`. Consider lazy-importing.

---

## Already Done Well

| Item | Status |
|------|--------|
| LICENSE (MIT) | ✅ |
| CI pipeline (GitHub Actions) | ✅ ruff + format + mypy + pytest + build |
| pre-commit hooks | ✅ ruff, mypy, trailing-whitespace, yaml check |
| .editorconfig | ✅ |
| .env.example | ✅ |
| CONTRIBUTING.md | ✅ |
| Ruff config | ✅ |
| Mypy strict mode | ✅ |
| Test coverage | ✅ 519 tests, all passing |
| Package metadata | ✅ version, authors, URLs |
| Error handling | ✅ logging throughout, except swallow with warning |
| Rate limiting | ✅ per-service configurable delays |
| Caching | ✅ diskcache with TTL |
| Module architecture | ✅ clean base class, registry, modular CLI |
| CLI argparse | ✅ well-organized groups |
| Wayback fix | ✅ HTTP→HTTPS normalization already applied |

---

## Recommended Release Checklist

- [ ] Create CHANGELOG.md
- [ ] `git rm -r --cached build/ cache.db test_cache/ .mypy_cache/ .pytest_cache/ .ruff_cache/ .coverage`
- [ ] `git rm --cached from.txt to.txt` (or move to samples/)
- [ ] Update README deprecation notice (or remove it)
- [ ] Fix README Quick Start to use `pip install -e .`
- [ ] Run `pre-commit autoupdate` to bump hook versions
- [ ] Tag v3.0.0 and push
