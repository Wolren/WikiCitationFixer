"""
Pipeline orchestrator.

Chains multiple CitationModules together and runs them over every
citation template found in a Wikipedia wikitext source file.
"""

from __future__ import annotations

import re
import threading
import urllib.parse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from wikifix.base import CitationModule
from wikifix.config import ApiConfig, CitationStats, Mode
from wikifix.logger import get_logger
from wikifix.services import ApiClient

log = get_logger()


_NO_WRAP_SECTION_RE = re.compile(
    r"^==\s*(?:See also|Further reading|External links|Bibliography|"
    r"References|Sources|Works cited)\s*==\s*$",
    re.IGNORECASE | re.MULTILINE,
)

_ALL_SECTION_RE = re.compile(r"^==\s*(.+?)\s*==\s*$", re.MULTILINE)


def _in_no_wrap_section(text: str, pos: int) -> bool:
    """True when *pos* lies inside a reference-list-ish section.

    TS parity: bare citations in See also / Further reading / External
    links / Bibliography / References / Sources / Works cited sections are
    never wrapped in <ref> tags. The *last* heading before *pos* decides.
    """
    last_heading = None
    for m in _ALL_SECTION_RE.finditer(text):
        if m.start() > pos:
            break
        last_heading = m
    if last_heading is None:
        return False
    return _NO_WRAP_SECTION_RE.match(last_heading.group(0)) is not None


_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "at",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "with",
    }
)


@dataclass
class _ProcessResult:
    """Intermediate result from processing a single citation match."""

    body: str
    template_type: str
    changes: dict[str, bool]
    renames: dict[str, str]
    drops: set[str]
    idx: int
    title: str
    ref_name: str | None = None


class CitationPipeline:
    """Runs a sequence of modules over all cite templates in a file."""

    CITATION_RE = re.compile(
        r"{{(?:[Cc]ite\s+\w+|[Cc]itation)"
        r"((?:[^{}]|{{[^{}]*}})*)"
        r"}}",
        re.DOTALL,
    )

    def __init__(
        self,
        modules: list[CitationModule],
        mode: Mode = Mode.INCREMENTAL,
        api_config: ApiConfig = ApiConfig(),
        author_style: str = "normal",
        refresh_authors: bool = False,
        max_authors: int = 6,
        ids_to_fetch: list[str] | None = None,
        force_archive_all: bool = False,
        create_archive: bool = False,
        ref_names: bool = False,
        strip_issn: bool = False,
        spacing_style: str = "standard",
        diff: bool = False,
        skip_org_authors: bool = False,
        upgrade_https: bool = True,
        rename_ref_names: bool = False,
    ):
        """Runs a sequence of modules over all cite templates in a file.

        Args:
            modules:
                Ordered list of CitationModule instances to run on each citation.
            mode:
                Mode.INCREMENTAL (default) or Mode.FORCE_REFRESH.
            api_config:
                ApiConfig dataclass holding rate-limit delays.
            author_style:
                "normal" or "vancouver".
        refresh_authors:
            Fetch full given names from APIs.
        max_authors:
            Cap author output (0=unlimited).
        ids_to_fetch:
            Identifiers to enrich (issn, pmid, pmc, s2cid, qid).
        force_archive_all:
            Archive all template types, not just cite web/news.
        create_archive:
            Submit unarchived URLs to Wayback for snapshot creation.
        ref_names:
            Auto-generate ref names from first author surname + year.
        strip_issn:
            Remove ISSN when DOI is present.
        diff:
            Print unified diff of input vs output after processing.
        """
        self.modules = modules
        self.mode = mode
        self.api = ApiClient(api_config, mode)
        self.author_style = author_style
        self.refresh_authors = refresh_authors
        self.max_authors = max_authors
        self.ids_to_fetch = ids_to_fetch or ["issn", "pmid", "pmc", "s2cid", "qid"]
        self.force_archive_all = force_archive_all
        self.create_archive = create_archive
        self.ref_names = ref_names
        self.strip_issn = strip_issn
        self.spacing_style = spacing_style
        self.diff = diff
        self.skip_org_authors = skip_org_authors
        self.upgrade_https = upgrade_https
        self.rename_ref_names = rename_ref_names

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def process_file(self, input_path: Path, output_path: Path) -> None:
        """Read wikitext, process all citations, write result."""
        self._print_header()

        text = input_path.read_text(encoding="utf-8")
        matches = list(self.CITATION_RE.finditer(text))
        log.info("Found %d citation templates", len(matches))

        # Pre-scan identifiers for duplicate detection
        first_seen = {}
        for m in matches:
            body = m.group(1)
            doi = self._extract_doi(body)
            pmid = self._extract_pmid(body)
            key = doi or pmid
            if key and key not in first_seen:
                first_seen[key] = m.start()

        stats = CitationStats(total=len(matches))
        ref_renames: dict[str, str] = {}
        used_ref_names: set[str] = set(
            m.group(1) for m in re.finditer(r'<ref\s+name\s*=\s*"([^"]*)"', text)
        )

        # Parallel processing (bounded by semaphore to avoid unbounded queue)
        sorted_matches = list(enumerate(matches))
        results: list[_ProcessResult | None] = [None] * len(matches)
        stats_lock = threading.Lock()
        submit_sem = threading.Semaphore(self.api.config.max_workers * 2)

        with ThreadPoolExecutor(max_workers=self.api.config.max_workers) as pool:
            fut_map: dict[Any, dict[str, Any]] = {}

            for sorted_idx, match in sorted_matches:
                submit_sem.acquire()
                title = self._extract_title(match.group(1))
                log.info("  Queuing [%d/%d] %s...", sorted_idx + 1, len(matches), title)
                fut = pool.submit(self._process_one, match, first_seen)
                fut_map[fut] = {"idx": sorted_idx, "title": title}

            for future in as_completed(fut_map):
                info = fut_map[future]
                sorted_idx = info["idx"]
                title = info["title"]
                try:
                    result = future.result(timeout=120)
                except TimeoutError:
                    log.warning(
                        "  Citation timed out [%d/%d] %s",
                        sorted_idx + 1,
                        len(matches),
                        title,
                    )
                    result = None
                except Exception as exc:
                    log.warning(
                        "  Citation failed [%d/%d] %s: %s",
                        sorted_idx + 1,
                        len(matches),
                        title,
                        exc,
                    )
                    result = None
                results[sorted_idx] = result
                submit_sem.release()
                if result is None:
                    log.warning(
                        "  No result for [%d/%d] %s",
                        sorted_idx + 1,
                        len(matches),
                        title,
                    )
                    continue
                # Accumulate stats under lock
                with stats_lock:
                    for k, v in result.changes.items():
                        stats.module_stats[k] = stats.module_stats.get(k, 0) + (
                            1 if v else 0
                        )

        # Segment-based patch-back (O(L) instead of O(N*L))
        segments: list[str] = []
        cursor = 0
        for sorted_idx, match in sorted_matches:
            result = results[sorted_idx]
            if result is None:
                continue
            body = result.body
            # Apply deferred param renames and drops
            if result.renames:
                body = self._apply_renames(body, result.renames)
            if result.drops:
                body = self._apply_drops(body, result.drops)
            # Strip ISSN when DOI present
            if self.strip_issn and re.search(r"\|\s*doi\s*=", body):
                body = re.sub(r"\|\s*issn\s*=[^\|}]+", "", body)
            # Append text since last match + the new citation
            segments.append(text[cursor : match.start()])
            segments.append("{{")
            segments.append(result.template_type)
            segments.append(body)
            segments.append("}}")
            cursor = match.end()
            if any(result.changes.values()):
                changed = ", ".join(k for k, v in result.changes.items() if v)
                log.info("  -> %s", changed)
        segments.append(text[cursor:])
        text = "".join(segments)

        # Build new match offsets for ref-name pass by re-scanning
        if self.ref_names:
            new_matches = list(self.CITATION_RE.finditer(text))
            ref_ops: list[tuple[int, str, int, str | None]] = []
            for sorted_idx, (orig_idx, _) in enumerate(sorted_matches):
                result = results[orig_idx]
                if result is None or sorted_idx >= len(new_matches):
                    continue
                pos = new_matches[sorted_idx].start()
                existing_name, ref_tag = CitationPipeline._find_existing_ref_name(
                    text, pos, result.ref_name
                )
                if not ref_tag:
                    continue
                if existing_name is not None and not existing_name.startswith(":"):
                    # TS parity: an existing explicit name is preserved unless
                    # rename_ref_names is requested.
                    if not self.rename_ref_names:
                        continue
                # TS parity: never wrap bare citations in reference-list-ish
                # sections (See also / Further reading / External links /
                # Bibliography / References / Sources / Works cited).
                if _in_no_wrap_section(text, pos):
                    continue
                name = CitationPipeline._extract_first_author(result.body)
                year = CitationPipeline._extract_ref_year(result.body)
                if name and year:
                    ref_name = f"{name}{year}"
                elif name:
                    ref_name = name
                else:
                    fallback = CitationPipeline._generate_fallback_ref_name(
                        result.body, result.template_type
                    )
                    if not fallback:
                        continue
                    ref_name = fallback
                if ref_name.isdigit():
                    ref_name = f"ref-{ref_name}"
                ref_name = CitationPipeline._unique_ref_name(ref_name, used_ref_names)
                used_ref_names.add(ref_name)
                ref_ops.append((pos, ref_name, len(ref_tag), existing_name))

            # Apply ref name insertions/updates in reverse order
            for pos, ref_name, tag_len, existing_name in reversed(ref_ops):
                if existing_name:
                    text = text.replace(
                        f'name="{existing_name}"', f'name="{ref_name}"', 1
                    )
                    if existing_name != ref_name:
                        ref_renames[existing_name] = ref_name
                else:
                    text = (
                        text[: pos - tag_len] + f'<ref name="{ref_name}">' + text[pos:]
                    )

        # Final pass: apply all ref renames globally
        for old_name, new_name in ref_renames.items():
            escaped = re.escape(old_name)
            text = re.sub(
                rf'<ref\s+name\s*=\s*"{escaped}"\s*(/?>|>)',
                self._make_ref_rename(new_name),
                text,
            )
            text = re.sub(
                rf"<ref\s+name\s*=\s*'{escaped}'\s*(/?>|>)",
                self._make_ref_rename(new_name),
                text,
            )
            text = re.sub(
                rf"<ref\s+name\s*=\s*{escaped}(\s*/?>|>)",
                self._make_ref_rename(new_name),
                text,
            )

        output_path.write_text(text, encoding="utf-8")
        self._print_summary(stats)

    def _process_one(
        self, match: re.Match[str], first_seen: dict[str, int]
    ) -> _ProcessResult | None:
        """Run all modules on a single citation match (thread-safe)."""
        try:
            body = match.group(1)
            template_type = self._detect_type(match.group(0))
            title = self._extract_title(body)
            doi = self._extract_doi(body)
            pmid = self._extract_pmid(body)
            is_dup = False
            if doi:
                is_dup = match.start() != first_seen.get(doi)
            elif pmid and not is_dup:
                is_dup = match.start() != first_seen.get(pmid)
            context = {
                "template_type": template_type,
                "doi": doi,
                "pmid": pmid,
                "title": title,
                "is_duplicate": is_dup,
                "mode": self.mode,
                "api": self.api,
                "author_style": self.author_style,
                "refresh_authors": self.refresh_authors,
                "max_authors": self.max_authors,
                "ids_to_fetch": self.ids_to_fetch,
                "force_archive_all": self.force_archive_all,
                "create_archive": self.create_archive,
                "strip_issn": self.strip_issn,
                "spacing_style": getattr(self, "spacing_style", "standard"),
                "skip_org_authors": self.skip_org_authors,
                "upgrade_https": self.upgrade_https,
            }
            overall_changes: dict[str, bool] = {}
            all_renames: dict[str, str] = {}
            all_drops: set[str] = set()
            for mod in self.modules:
                result = mod.process(body, context)
                body = result.text
                if result.new_template_type:
                    template_type = result.new_template_type
                if result.rename_params:
                    all_renames.update(result.rename_params)
                if result.drop_params:
                    all_drops.update(result.drop_params)
                overall_changes.update(result.changes)

            # Extract ref name from the original input text
            _orig_prefix = match.string[: match.start()]
            _ref_m = re.search(r"<ref\s*([^>]*)>\s*$", _orig_prefix)
            _ref_name = None
            if _ref_m:
                _nm = re.search(r'name\s*=\s*"([^"]*)"', _ref_m.group(1), re.IGNORECASE)
                _ref_name = _nm.group(1) if _nm else None

            log.info("[done] %s", title)
            return _ProcessResult(
                body=body,
                template_type=template_type,
                changes=overall_changes,
                renames=all_renames,
                drops=all_drops,
                idx=match.start(),
                title=title,
                ref_name=_ref_name,
            )
        except Exception as e:
            log.error("  ERROR processing citation: %s", e)
            return None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _first_word(text: str) -> str | None:
        """Return the first non-stopword from *text*, stripping wikilinks."""
        for word in text.split():
            clean = word.strip("[]")
            if clean.lower() not in _STOPWORDS:
                return clean.capitalize()
        return None

    @staticmethod
    def _make_ref_rename(new_name: str) -> Callable[[re.Match[str]], str]:
        """Create a replacement callback for ref name global renames."""

        def _repl(m: re.Match[str]) -> str:
            return f'<ref name="{new_name}"{m.group(1)}'

        return _repl

    @staticmethod
    def _apply_renames(body: str, renames: dict[str, str]) -> str:
        """Rename parameters in a citation body dict.

        Handles the case where both old and new names exist by using
        a three-way swap (old→interim, new→old, interim→new) so no
        data is lost.
        """
        for old, new in renames.items():
            if old == new:
                continue
            old_re = re.compile(rf"\|\s*{re.escape(old)}\s*=\s*([^|]*)")
            if not old_re.search(body):
                continue
            new_re = re.compile(rf"\|\s*{re.escape(new)}\s*=\s*([^|]*)")
            if new_re.search(body):
                interim = f"__{old}_to_{new}__"
                body = old_re.sub(lambda m: f"| {interim} = {m.group(1).strip()}", body)
                body = new_re.sub(lambda m: f"| {old} = {m.group(1).strip()}", body)
                body = re.compile(rf"\|\s*{re.escape(interim)}\s*=\s*([^|]*)").sub(
                    lambda m: f"| {new} = {m.group(1).strip()}", body
                )
            else:
                body = old_re.sub(lambda m: f"| {new} = {m.group(1).strip()}", body)
        return body

    @staticmethod
    def _apply_drops(body: str, drop: set[str]) -> str:
        """Remove parameters from a citation body."""
        for param in drop:
            body = re.sub(rf"\|\s*{re.escape(param)}\s*=\s*[^|]+", "", body)
        # Clean up double pipes from removal
        body = re.sub(r"\|\s*\|", "|", body)
        return body

    @staticmethod
    def _find_existing_ref_name(
        text: str, pos: int, existing: str | None = None
    ) -> tuple[str | None, str | None]:
        """Determine the existing ref tag and name at position *pos*."""
        if existing:
            return existing, f'<ref name="{existing}">'
        prefix = text[:pos]
        ref_m = re.search(r"<ref\s*([^>]*)>\s*$", prefix)
        if not ref_m:
            return None, None
        attrs = ref_m.group(1).strip()
        name_m = re.search(r'name\s*=\s*"([^"]*)"', attrs, re.IGNORECASE)
        return (name_m.group(1) if name_m else None), ref_m.group(0)

    @staticmethod
    def _extract_first_author(body: str) -> str | None:
        """Extract the first author's surname from a citation body."""
        for pattern in [
            r"\|\s*last\s*=\s*([^|]+)",
            r"\|\s*last1\s*=\s*([^|]+)",
            r"\|\s*vauthors\s*=\s*([^|,;]+)",
        ]:
            m = re.search(pattern, body)
            if m:
                raw = m.group(1).strip().rstrip(",").strip()
                return raw.split()[0]
        return None

    @staticmethod
    def _extract_ref_year(body: str) -> str | None:
        """Extract the year from a citation body."""
        for pattern in [r"\|\s*year\s*=\s*(\d{4})", r"\|\s*date\s*=\s*[^|]*?(\d{4})"]:
            ym = re.search(pattern, body)
            if ym:
                return ym.group(1)
        return None

    @staticmethod
    def _generate_fallback_ref_name(body: str, template_type: str) -> str | None:
        """Generate a fallback ref name when no author+year is available."""
        t = template_type.lower()
        if t.startswith("cite web"):
            for field in ("work", "website", "publisher"):
                fm = re.search(rf"\|\s*{field}\s*=\s*([^|]+)", body)
                if fm:
                    name = CitationPipeline._first_word(fm.group(1).strip())
                    if name:
                        return name
            um = re.search(r"\|\s*url\s*=\s*([^|]+)", body)
            if um:
                domain = urllib.parse.urlparse(um.group(1).strip()).netloc
                domain = domain.removeprefix("www.").split(".")[0]
                return domain.capitalize()
        tm = re.search(r"\|\s*title\s*=\s*([^|]+)", body)
        if tm:
            return CitationPipeline._first_word(tm.group(1).strip())
        return None

    @staticmethod
    def _unique_ref_name(ref_name: str, used_names: set[str]) -> str:
        """Ensure *ref_name* is unique, appending -2, -3, ... if needed."""
        if ref_name not in used_names:
            return ref_name
        suffix = 2
        while f"{ref_name}-{suffix}" in used_names:
            suffix += 1
        return f"{ref_name}-{suffix}"

    @staticmethod
    def _add_ref_name(
        text: str,
        pos: int,
        body: str,
        template_type: str,
        used_names: set[str],
        renames: dict[str, str],
        existing: str | None = None,
    ) -> str:
        """Generate a ref name from first author surname + year if missing.

        Populates *renames* with ``{old_name: new_name}`` for deferred
        global short-ref replacement.
        *used_names* tracks every name already assigned to prevent collisions.
        *existing* is the current ref name (or None to auto-detect from text).
        """
        existing_name, ref_tag = CitationPipeline._find_existing_ref_name(
            text, pos, existing
        )
        if not ref_tag:
            return text

        # Treat auto-generated names (:0, :1, ...) as unnamed
        if existing_name is not None and not existing_name.startswith(":"):
            name = CitationPipeline._extract_first_author(body)
            year = CitationPipeline._extract_ref_year(body)
            if not (name and year and existing_name == name):
                return text

        name = CitationPipeline._extract_first_author(body)
        year = CitationPipeline._extract_ref_year(body)

        if name and year:
            ref_name: str = f"{name}{year}"
        elif name:
            ref_name = name
        else:
            fallback = CitationPipeline._generate_fallback_ref_name(body, template_type)
            if not fallback:
                return text
            ref_name = fallback

        if ref_name.isdigit():
            ref_name = f"ref-{ref_name}"

        ref_name = CitationPipeline._unique_ref_name(ref_name, used_names)
        used_names.add(ref_name)

        # Insert name into the <ref> tag
        if existing_name:
            text = text.replace(f'name="{existing_name}"', f'name="{ref_name}"', 1)
        else:
            text = text[: pos - len(ref_tag)] + f'<ref name="{ref_name}">' + text[pos:]

        if existing_name and existing_name != ref_name:
            renames[existing_name] = ref_name

        return text

    @staticmethod
    def _detect_type(full_match: str) -> str:
        """Normalise the template name (cite journal, cite book, citation, …)."""
        m = re.match(r"\{\{(citation|cite\s*\w+)", full_match, re.IGNORECASE)
        return m.group(1).strip().lower() if m else "citation"

    @staticmethod
    def _extract_title(body: str) -> str:
        """Extract the |title= value for display in progress output."""
        m = re.search(r"\|\s*title\s*=\s*([^\|]+)", body)
        return m.group(1).strip()[:60] if m else "(no title)"

    @staticmethod
    def _extract_doi(body: str) -> str | None:
        """Extract the |doi= value from a citation body."""
        m = re.search(r"\|\s*doi\s*=\s*([^\|}]+)", body)
        return m.group(1).strip() if m else None

    @staticmethod
    def _extract_pmid(body: str) -> str | None:
        """Extract the |pmid= value from a citation body."""
        m = re.search(r"\|\s*pmid\s*=\s*(\d+)", body)
        return m.group(1).strip() if m else None

    # ------------------------------------------------------------------
    # I/O helpers
    # ------------------------------------------------------------------

    def _print_header(self) -> None:
        """Print a banner with pipeline configuration before processing."""
        mode_label = self.mode.name.replace("_", " ")
        log.info("=" * 80)
        log.info("WIKIFIX CITATION PIPELINE -- %s", mode_label)
        log.info("=" * 80)
        modules_str = ", ".join(m.name for m in self.modules)
        log.info("Active modules: %s", modules_str)
        log.info("Author style:     %s", self.author_style)
        ma = self.max_authors if self.max_authors > 0 else "unlimited"
        log.info("Max authors:      %s", ma)
        log.info("Refresh authors:  %s", self.refresh_authors)
        ids = ", ".join(self.ids_to_fetch)
        log.info("IDs to fetch:     %s", ids)
        log.info(
            "Archive scope:    %s",
            "all types" if self.force_archive_all else "cite web/news",
        )
        log.info("Create archive:   %s", self.create_archive)
        log.info("Ref names:        %s", self.ref_names)
        log.info("Strip ISSN:       %s", self.strip_issn)
        log.info("")

    def _print_summary(self, stats: CitationStats) -> None:
        """Print per-module change counts after processing all citations."""
        log.info("")
        log.info("=" * 80)
        log.info("ENHANCEMENT SUMMARY")
        log.info("=" * 80)
        log.info("Total citations processed: %d", stats.total)
        for k, v in sorted(stats.module_stats.items()):
            log.info("  + %s: %d", k, v)
        log.info("=" * 80)
