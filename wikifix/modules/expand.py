"""
Citation expansion module.

Fills in missing fields from external APIs when a citation has
a DOI, PMID, arXiv ID, or ISBN but lacks key metadata like
title, journal, authors, date, volume, issue, pages, or publisher.

Sources tried in order:
  - CrossRef (DOI → full metadata)
  - Europe PMC (DOI/PMID → full metadata)
  - arXiv API (arXiv ID → metadata)
  - Open Library (ISBN → book metadata)
"""

import html
import re
from typing import Any

from wikifix.base import CitationModule
from wikifix.config import Mode, ProcessingResult
from wikifix.field_utils import add_field, get_field, has_field
from wikifix.logger import get_logger

log = get_logger()


FIELD_ALIASES = {
    "journal": ["journal", "website", "work", "newspaper", "magazine"],
    "publisher": ["publisher", "publication-place"],
    "type": ["type", "series", "department"],
}


_WIKIPEDIA_PUBLISHER_SUFFIXES = [
    re.compile(p)
    for p in [
        r",?\s+(Publishing|Publishers|Publications|Published)\s*$",
        r",?\s+(Inc|Ltd|LLC|LLP|Corporation|Corp|Company|Co|KG)\s*\.?\s*$",
        r",?\s+&?\s*(Co|Company|Associates|Partners)\s*\.?\s*$",
        r"\s+AG\s*$",
        r"\s+[Gg]mb[Hh]\s*$",
        r"\s+S\.\s*A\.?\s*$",
        r"\s+S\.?\s*p\.?\s*a\.?\s*$",
        r"\s+S\.?\s*r\.?\s*l\.?\s*$",
        r"\s+B\.?\s*V\.?\s*$",
        r"\s+S\.?\s*A\.?\s*S\.?\s*$",
        r"\s+Verlag\s*$",
    ]
]


def _clean_publisher(pub: str) -> str:
    result = pub.strip()
    result = re.sub(r"\s*\([^)]*\)\s*$", "", result).strip()
    for pattern in _WIKIPEDIA_PUBLISHER_SUFFIXES:
        result = pattern.sub("", result).strip()
    return result if result else pub.strip()


def _clean_journal(name: str) -> str:
    """Clean a journal/website/work name per Wikipedia conventions.

    Strips parenthetical English translations and normalises whitespace.
    """
    result = name.strip()
    result = re.sub(r"\s*\([^)]*\)\s*$", "", result).strip()
    return result if result else name.strip()


def _format_date_from_parts(date_parts: list[int]) -> str:
    """Format [year, month, day] list into Wikipedia date string."""
    if not date_parts:
        return ""
    parts = date_parts
    month_map = {
        1: "January",
        2: "February",
        3: "March",
        4: "April",
        5: "May",
        6: "June",
        7: "July",
        8: "August",
        9: "September",
        10: "October",
        11: "November",
        12: "December",
    }
    year = parts[0]
    month = month_map.get(parts[1], parts[1]) if len(parts) >= 2 else None
    day = parts[2] if len(parts) >= 3 else None
    if day and month:
        return f"{day} {month} {year}"
    if month:
        return f"{month} {year}"
    return str(year)


def _format_date_string(s: str) -> str:
    """Parse a date string (YYYY-MM-DD or YYYY) into Wikipedia format."""
    s = s.strip()
    parts = s.split("-")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        return _format_date_from_parts([int(parts[0]), int(parts[1]), int(parts[2])])
    if len(parts) == 1 and parts[0].isdigit():
        return parts[0]
    return s


# ISO 639-1 codes → English names (TS LANGUAGE_MAP parity)
_LANGUAGE_MAP = {
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "ru": "Russian",
    "ja": "Japanese",
    "zh": "Chinese",
    "ar": "Arabic",
    "nl": "Dutch",
    "ko": "Korean",
    "sv": "Swedish",
    "no": "Norwegian",
    "da": "Danish",
    "fi": "Finnish",
    "pl": "Polish",
    "tr": "Turkish",
    "he": "Hebrew",
    "th": "Thai",
    "cs": "Czech",
    "hu": "Hungarian",
    "ro": "Romanian",
    "uk": "Ukrainian",
    "el": "Greek",
    "id": "Indonesian",
    "ms": "Malay",
    "vi": "Vietnamese",
    "bn": "Bengali",
    "ta": "Tamil",
    "te": "Telugu",
    "mr": "Marathi",
    "hi": "Hindi",
}

# Wikipedia language code for the target wiki (default en)
_WIKI_LANGUAGE = "en"


def set_wiki_language(lang: str | None) -> None:
    """Set the target wiki language (used for language detection)."""
    global _WIKI_LANGUAGE
    if lang and lang != "en":
        _WIKI_LANGUAGE = lang


def _normalize_language_code(lang: str) -> str | None:
    """Normalize a language name/code to a 2-letter ISO code (TS parity)."""
    lower = lang.strip().lower()
    if len(lower) == 2 and re.fullmatch(r"[a-z]{2}", lower):
        return lower
    for code, name in _LANGUAGE_MAP.items():
        if name.lower() == lower or name.lower().startswith(lower):
            return code
    return None


# CrossRef type → citation template hint (TS CROSSREF_TYPE_MAP parity)
_CROSSREF_TYPE_MAP = {
    "journal-article": "cite journal",
    "journal-issue": "cite journal",
    "book-chapter": "cite book",
    "monograph": "cite book",
    "reference-book": "cite book",
    "book": "cite book",
    "book-set": "cite book",
    "edited-book": "cite book",
    "proceedings": "cite conference",
    "proceedings-article": "cite conference",
    "report": "cite report",
    "report-series": "cite report",
    "dissertation": "cite thesis",
    "posted-content": "cite web",
    "dataset": "cite web",
    "standard": "cite web",
    "peer-review": "cite journal",
    "other": "cite web",
}

# Core fields that suppress expansion when all present (TS hasAllCoreFields)
_CORE_FIELDS = [
    "title",
    "date",
    "journal",
    "author",
    "author1",
    "publisher",
    "volume",
    "issue",
    "pages",
    "doi",
    "issn",
]


def _has_all_core_fields(text: str) -> bool:
    """True when every core field has a non-empty value (TS parity)."""
    for field in _CORE_FIELDS:
        val = get_field(text, field)
        if not val or not val.strip():
            return False
    return True


class ExpandModule(CitationModule):
    """Expand citations with metadata from external APIs."""

    name = "expand"
    description = "Expand citations with metadata from DOI/PMID/arXiv/ISBN"

    @staticmethod
    def _can_use_journal(template_type: str) -> bool:
        """journal is only valid for cite journal and CS2 citation templates."""
        t = template_type.lower()
        return t in ("citation",) or t.startswith("cite journal")

    @staticmethod
    def _container_field(template_type: str) -> str:
        """Return the appropriate container field for the template type."""
        t = template_type.lower()
        if t.startswith("cite journal") or t == "citation":
            return "journal"
        if t.startswith("cite web"):
            return "website"
        if t.startswith("cite news"):
            return "newspaper"
        if t.startswith("cite magazine"):
            return "magazine"
        return "journal"  # fallback

    @staticmethod
    def _apply_epmc_fields(
        text: str,
        epmc: dict[str, Any],
        template_type: str,
        force: bool = False,
        journal_fallback: str | None = None,
        extract_ids: bool = False,
    ) -> str:
        """Apply Europe PMC metadata fields to a citation body."""
        if force or not has_field(text, "title"):
            title = epmc.get("title")
            if title:
                text = add_field(text, "title", html.unescape(title), force=force)
        j_field = ExpandModule._container_field(template_type)
        if force or not has_field(text, j_field):
            j = epmc.get("journalTitle") or journal_fallback
            if j and (
                j_field != "journal" or ExpandModule._can_use_journal(template_type)
            ):
                text = add_field(text, j_field, _clean_journal(j), force=force)
        if not template_type.lower().startswith("cite book"):
            if (force or not has_field(text, "volume")) and epmc.get("volume"):
                text = add_field(text, "volume", str(epmc["volume"]), force=force)
        if (force or not has_field(text, "issue")) and epmc.get("issue"):
            text = add_field(text, "issue", str(epmc["issue"]), force=force)
        if (
            not has_field(text, "page")
            and not has_field(text, "pages")
            and not has_field(text, "article-number")
        ):
            p = epmc.get("pageInfo")
            if p:
                text = add_field(text, "pages", p, force=force)
        if force or not has_field(text, "date"):
            d = epmc.get("firstPublicationDate") or epmc.get("pubYear")
            if d:
                text = add_field(text, "date", _format_date_string(str(d)), force=force)
        if extract_ids:
            if force or not has_field(text, "pmid"):
                pid = epmc.get("source") == "MED" and epmc.get("id")
                if pid:
                    text = add_field(text, "pmid", str(pid), force=force)
            if force or not has_field(text, "pmc"):
                pmcid = epmc.get("pmcid") or (
                    epmc.get("id") if epmc.get("source") == "PMC" else None
                )
                if pmcid:
                    text = add_field(
                        text, "pmc", str(pmcid).removeprefix("PMC"), force=force
                    )
        return text

    @staticmethod
    def _apply_crossref_fields(
        text: str,
        msg: dict[str, Any],
        template_type: str,
        force: bool = False,
    ) -> str:
        """Apply CrossRef metadata fields to a citation body."""
        if force or not has_field(text, "title"):
            title = msg.get("title", [None])[0]
            if title:
                text = add_field(text, "title", html.unescape(title), force=force)

        if force or not has_field(text, "journal"):
            container = (msg.get("container-title") or [None])[0]
            if container:
                field = ExpandModule._container_field(template_type)
                if field != "journal" or ExpandModule._can_use_journal(template_type):
                    text = add_field(
                        text, field, _clean_journal(container), force=force
                    )

        if not template_type.lower().startswith("cite book"):
            if force or not has_field(text, "volume"):
                vol = msg.get("volume")
                if vol:
                    text = add_field(text, "volume", str(vol), force=force)

        if (force or not has_field(text, "issue")) and not has_field(text, "number"):
            issue = msg.get("issue")
            if issue:
                text = add_field(text, "issue", str(issue), force=force)

        if has_field(text, "page") and has_field(text, "pages"):
            pass
        elif has_field(text, "article-number"):
            pass
        elif force or not (has_field(text, "page") or has_field(text, "pages")):
            pages = msg.get("page")
            if pages:
                fld = "pages" if not has_field(text, "page") else "page"
                text = add_field(text, fld, pages, force=force)

        if (force or not has_field(text, "date")) and not has_field(text, "year"):
            date_parts = msg.get("published-print", {}).get("date-parts", [None])[0]
            if not date_parts:
                date_parts = msg.get("published-online", {}).get("date-parts", [None])[
                    0
                ]
            if not date_parts:
                date_parts = msg.get("issued", {}).get("date-parts", [None])[0]
            if date_parts:
                date_str = _format_date_from_parts(date_parts)
                if date_str:
                    text = add_field(text, "date", date_str, force=force)

        if force or not has_field(text, "publisher"):
            t = template_type.lower()
            if not t.startswith("cite journal"):
                pub = msg.get("publisher")
                if pub:
                    text = add_field(
                        text, "publisher", _clean_publisher(pub), force=force
                    )
        return text

    @staticmethod
    def _apply_datacite_fallback_fields(
        text: str, dc: dict[str, Any], template_type: str, changes: dict[str, bool]
    ) -> str:
        """Apply DataCite metadata (Crossref-shaped) when CrossRef is missing.

        Mirrors TS expandCitation's DataCite fallback path: fills title,
        container-title, date, publisher, volume, issue, pages, DOI, ISSN,
        authors, type hint, and language detection.
        """
        if not dc:
            return text
        if not has_field(text, "title"):
            titles = dc.get("title") or []
            if titles and titles[0]:
                text = add_field(text, "title", html.unescape(titles[0]))
                changes["expanded-title"] = True
        if not has_field(text, "journal"):
            container = dc.get("container-title") or []
            if container and container[0]:
                text = add_field(text, "journal", _clean_journal(container[0]))
                changes["expanded-journal"] = True
        if not has_field(text, "date"):
            dp = None
            online = dc.get("published-online") or {}
            if online.get("date-parts"):
                dp = online["date-parts"][0]
            if not dp and dc.get("publicationYear"):
                dp = [dc["publicationYear"]]
            if dp:
                text = add_field(text, "date", _format_date_from_parts(dp))
                changes["expanded-date"] = True
        if not has_field(text, "publisher") and dc.get("publisher"):
            text = add_field(text, "publisher", _clean_publisher(dc["publisher"]))
            changes["expanded-publisher"] = True
        if not has_field(text, "volume") and dc.get("volume"):
            text = add_field(text, "volume", str(dc["volume"]))
            changes["expanded-volume"] = True
        if not has_field(text, "issue") and dc.get("issue"):
            text = add_field(text, "issue", str(dc["issue"]))
            changes["expanded-issue"] = True
        if (
            not has_field(text, "pages")
            and not has_field(text, "page")
            and dc.get("page")
        ):
            text = add_field(text, "pages", str(dc["page"]))
            changes["expanded-pages"] = True
        if not has_field(text, "doi") and dc.get("DOI"):
            text = add_field(text, "doi", dc["DOI"])
            changes["expanded-doi"] = True
        if not has_field(text, "issn"):
            issns = dc.get("ISSN") or []
            if issns:
                text = add_field(text, "issn", issns[0])
                changes["expanded-issn"] = True
        if not has_field(text, "author1") and dc.get("author"):
            formatted = ExpandModule._fmt_authors(dc["author"])
            if formatted:
                text = add_field(text, "author1", formatted)
                changes["expanded-authors"] = True
        if dc.get("type") and not has_field(text, "_template_hint"):
            hint = _CROSSREF_TYPE_MAP.get(dc["type"])
            if hint:
                text = add_field(text, "_template_hint", hint)
                changes["expanded-type"] = True
        # Language detection for non-English wikis (TS parity)
        if (
            dc.get("language")
            and not has_field(text, "language")
            and _WIKI_LANGUAGE != "en"
        ):
            normalized = _normalize_language_code(dc["language"])
            if normalized and normalized != _WIKI_LANGUAGE:
                text = add_field(text, "language", normalized)
                changes["expanded-language"] = True
        return text

    @staticmethod
    def _fmt_authors(authors: list[dict[str, Any]]) -> str:
        """Format author list as ``Family, Given; ...`` (TS fmtAuthors parity)."""
        parts = []
        for a in authors:
            last = (a.get("family") or "").strip()
            first = (a.get("given") or "").strip()
            parts.append(f"{last}, {first}" if first else last)
        return "; ".join(p for p in parts if p)

    def _expand_from_doi(
        self, text: str, doi: str, api: Any, template_type: str, force: bool = False
    ) -> str:
        """Fetch CrossRef + Europe PMC metadata in parallel, apply fields.

        Falls back to DataCite when CrossRef returns nothing (TS parity),
        fills language when the target wiki is non-English, and fetches
        an OA URL from Unpaywall when no URL is present.
        """
        changes: dict[str, bool] = {}
        tasks = [
            ("crossref", lambda d=doi: api.fetch_crossref(d)),
            ("europepmc", lambda d=doi: api.fetch_europepmc(d)),
        ]
        results = api.concurrent_fetch(tasks, max_workers=2)

        msg = results.get("crossref")
        if msg:
            text = self._apply_crossref_fields(text, msg, template_type, force=force)

        epmc = results.get("europepmc")
        if epmc:
            journal_fallback = epmc.get("bookOrReportDetails", {}).get("publisher")
            text = self._apply_epmc_fields(
                text, epmc, template_type, force, journal_fallback, extract_ids=True
            )

        # DataCite fallback when CrossRef had nothing (TS needDataCite path)
        if not msg:
            dc = api.fetch_datacite(doi)
            if dc:
                text = self._apply_datacite_fallback_fields(
                    text, dc, template_type, changes
                )
        return text

    def _expand_from_pmid(
        self, text: str, pmid: str, api: Any, template_type: str, force: bool = False
    ) -> str:
        """Fill fields from Europe PMC by PMID."""
        epmc = api.pmid_to_metadata_europepmc(pmid)
        if epmc:
            text = self._apply_epmc_fields(text, epmc, template_type, force)
        return text

    def _expand_from_arxiv(
        self, text: str, arxiv_id: str, api: Any, force: bool = False
    ) -> str:
        """Fill fields from arXiv API."""
        data = api.fetch_arxiv(arxiv_id)
        if not data:
            return text
        if force or not has_field(text, "title"):
            if data.get("title"):
                text = add_field(text, "title", data["title"], force=force)
        if force or not has_field(text, "date"):
            if data.get("date"):
                text = add_field(text, "date", data["date"], force=force)
        if force or not has_field(text, "doi"):
            if data.get("doi"):
                text = add_field(text, "doi", data["doi"], force=force)
        return text

    def _expand_from_isbn(
        self, text: str, isbn: str, api: Any, force: bool = False
    ) -> str:
        """Fill fields from Open Library by ISBN."""
        data = api.fetch_openlibrary(isbn)
        if not data:
            return text
        if force or not has_field(text, "title"):
            if data.get("title"):
                text = add_field(text, "title", data["title"], force=force)
        if force or not has_field(text, "date"):
            if data.get("date"):
                text = add_field(text, "date", data["date"], force=force)
        if force or not has_field(text, "publisher"):
            if data.get("publisher"):
                text = add_field(
                    text, "publisher", _clean_publisher(data["publisher"]), force=force
                )
        return text

    def _extract_doi_from_url(self, text: str) -> str | None:
        """Extract a DOI from |url=https://doi.org/... if no |doi= already exists.

        Mirrors TS extractDoiFromUrl: requires the ``10.`` prefix and strips
        trailing punctuation that isn't part of the DOI (per MOS).
        """
        if has_field(text, "doi"):
            return None
        url_m = re.search(r"\|\s*url\s*=\s*([^\|}]+)", text)
        if not url_m:
            return None
        url = url_m.group(1).strip()
        m = re.match(r"https?://(?:dx\.)?doi\.org/(10\.\S+)", url, re.IGNORECASE)
        if m:
            return re.sub(r"[.,;:)\]}>\s]+$", "", m.group(1))
        return None

    def _expand_from_title(
        self, text: str, title: str, api: Any, template_type: str
    ) -> str:
        """Search for a DOI by title, then expand from it."""
        doi = api.doi_from_title(title)
        if doi:
            text = self._expand_from_doi(text, doi, api, template_type)
        return text

    def process(self, text: str, context: dict[str, Any]) -> ProcessingResult:
        """Fill in missing citation fields from DOI/PMID/arXiv/ISBN metadata."""
        start = text
        api = context.get("api")
        mode: Mode = context.get("mode", Mode.INCREMENTAL)
        if not api:
            return ProcessingResult(text=text, changes={"expand": False})

        doi = context.get("doi")
        pmid = context.get("pmid")
        template_type = context.get("template_type", "citation")
        arxiv_m = re.search(r"\|\s*arxiv\s*=\s*([^\|}]+)", text)
        arxiv_id = arxiv_m.group(1).strip() if arxiv_m else None
        isbn_m = re.search(r"\|\s*isbn\s*=\s*([^\|}]+)", text)
        isbn = isbn_m.group(1).strip() if isbn_m else None

        # Extract DOI from |url= if no explicit |doi= field
        if not doi:
            doi = self._extract_doi_from_url(text)

        # Early-out when all core fields are present and not forcing
        # (TS hasAllCoreFields parity)
        if mode != Mode.FORCE_REFRESH and not context.get("force", False):
            if _has_all_core_fields(text) and not doi:
                return ProcessingResult(text=text, changes={"expand": False})

        # Force-refresh: when a DOI is present, strip all expandable fields
        # and re-fetch from CrossRef/Europe PMC. Without a DOI there is no
        # reliable source to re-fetch from, so run incrementally.
        is_book = template_type.lower().startswith("cite book")
        if mode == Mode.FORCE_REFRESH and doi:
            strip_fields = [
                "title",
                "journal",
                "website",
                "work",
                "newspaper",
                "magazine",
                "issue",
                "pages",
                "page",
                "date",
                "publisher",
            ]
            if not is_book:
                strip_fields.append("volume")
            text = re.sub(
                r"\|\s*(?:" + "|".join(strip_fields) + r")\s*=[^\|]+",
                "",
                text,
            )
            force = True
        else:
            force = False

        if doi:
            text = self._expand_from_doi(text, doi, api, template_type, force=force)
        if pmid:
            text = self._expand_from_pmid(text, pmid, api, template_type)
        if arxiv_id:
            text = self._expand_from_arxiv(text, arxiv_id, api)
        if isbn:
            text = self._expand_from_isbn(text, isbn, api)

        # Unpaywall OA URL when no URL present (TS parity, requires email)
        if doi and not has_field(text, "url") and not has_field(text, "doi-access"):
            oa = api.fetch_unpaywall(doi)
            if oa and oa.get("best_oa_location", {}).get("url"):
                text = add_field(text, "url", oa["best_oa_location"]["url"])
                text = add_field(text, "url-access", "free")
                log.info("    + Added OA URL from Unpaywall")

        # Title→DOI expansion: if no DOI was found and no expansion happened, try title
        if not doi and not pmid and not arxiv_id and not isbn:
            title_val = context.get("title") or get_field(text, "title")
            if title_val:
                text = self._expand_from_title(text, title_val, api, template_type)

        changed = text != start
        if changed:
            log.info("    + Expanded with metadata")
        return ProcessingResult(text=text, changes={"expand": changed})
