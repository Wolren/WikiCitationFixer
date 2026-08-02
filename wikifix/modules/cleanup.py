"""
Cleanup module for common CS1/CS2 maintenance issues.

Fixes:
- Missing or empty |title=
- "Archived copy" / placeholder |title=
- |location= without |publisher= in cite book
- |work=/|journal=/|website= with |isbn= in books
- Periodical conflicts (cite web + |journal=, cite journal + |work=)
- |url-status= invalid values
- Both |page= and |pages=
- Deprecated parameters (month, day, coauthors, ...)
- Extra text in |volume=, |issue=, |page=, |edition=
- year/date conflict
- work/journal dedup in {{citation}}
- Orphaned |access-date= without |url=
- Orphaned |doi-broken-date= without |doi=
- Empty parameter values
- Common parameter name misspellings
- External links in text parameters (title, publisher, etc.)
- ISBN validation + ISBN-10 to ISBN-13 conversion
"""

import re
from datetime import datetime
from typing import Any

from wikifix.base import CitationModule
from wikifix.config import ProcessingResult
from wikifix.field_utils import add_field, get_field, has_field, remove_field, set_field
from wikifix.logger import get_logger
from wikifix.modules.dates import is_valid_calendar_date, month_index

log = get_logger()

# Deprecated CS1/CS2 parameters and their replacements (if any)
_DEPRECATED = frozenset(
    {
        "month",
        "day",
        "coauthors",
        "coauthor",
        "coeditors",
        "dateformat",
        "separator",
        "seperator",
        "author-separator",
        "author-name-separator",
    }
)
_DEPRECATED_RE = re.compile(
    r"\|\s*(?:" + "|".join(re.escape(p) for p in _DEPRECATED) + r")\s*=[^|]+"
)

_VALID_URL_STATUS = {"live", "dead", "unfit", "usurped", "bot: unknown"}

_ARCHIVED_COPY_PATTERNS = re.compile(
    r"^(archived\s+copy|untitled|no\s+title|\[no\s+title\]|resumo|"
    r"sin título|senza titolo|ohne titel|标题|タイトル)",
    re.IGNORECASE,
)

# Common parameter name typos → correct name
_TYPO_MAP = {
    "pubisher": "publisher",
    "piblisher": "publisher",
    "pblisher": "publisher",
    "joural": "journal",
    "journa": "journal",
    "jouurnal": "journal",
    "retreived": "access-date",
    "retrived": "access-date",
    "acces-date": "access-date",
    "accesdate": "access-date",
    "accessdate": "access-date",
    "accsess-date": "access-date",
    "volum": "volume",
    "volue": "volume",
    "iss": "issue",
    "issu": "issue",
    "edtion": "edition",
    "editon": "edition",
    "publication": "publisher",
    "publishr": "publisher",
    "publlisher": "publisher",
    "titl": "title",
    "tiitle": "title",
    "locatiion": "location",
    "locaton": "location",
    "lang": "language",
    "languge": "language",
    "languaage": "language",
    "lanugage": "language",
    "auther": "author",
    "journl": "journal",
    "edittion": "edition",
    "pulisher": "publisher",
    "isbn": "isbn",  # valid
    "issn": "issn",  # valid
    "url": "url",  # valid
    "doi": "doi",  # valid
    "pmid": "pmid",  # valid
    "pmc": "pmc",  # valid
}

# Wikipedia citation parameter aliases — canonical (hyphenated) form wins.
# Mirrors TS src/lib/cleanup.ts PARAM_ALIASES (Module:Citation/CS1/Configuration).
_PARAM_ALIASES = {
    "accessdate": "access-date",
    "archivedate": "archive-date",
    "archiveurl": "archive-url",
    "booktitle": "book-title",
    "airdate": "date",
    "air-date": "date",
    "displayauthors": "display-authors",
    "display-subjects": "display-authors",
    "lang": "language",
    "mailinglist": "mailing-list",
    "mapurl": "map-url",
    "nopp": "no-pp",
    "origyear": "orig-date",
    "orig-year": "orig-date",
    "serieslink": "series-link",
    "series-no": "series-number",
    "episodelink": "title-link",
    "authorlink": "author-link",
    "authorlink1": "author-link1",
    "authorlink2": "author-link2",
    "authorlink3": "author-link3",
    "authorlink4": "author-link4",
    "authorlink5": "author-link5",
    "author1-link": "author-link1",
    "author2-link": "author-link2",
    "author3-link": "author-link3",
    "author4-link": "author-link4",
    "author5-link": "author-link5",
    "subjectlink": "author-link",
    "subject-link": "author-link",
    "editor1-link": "editor-link1",
    "editor2-link": "editor-link2",
    "editor3-link": "editor-link3",
    "editor4-link": "editor-link4",
    "editor5-link": "editor-link5",
    "translator1-link": "translator-link1",
    "translator2-link": "translator-link2",
    "translator3-link": "translator-link3",
    "translator4-link": "translator-link4",
    "translator5-link": "translator-link5",
    "interviewer1-link": "interviewer-link1",
    "interviewer2-link": "interviewer-link2",
    "interviewer3-link": "interviewer-link3",
    "interviewer4-link": "interviewer-link4",
    "interviewer5-link": "interviewer-link5",
}

# Domains that are known HTTPS-capable and should be upgraded from http://.
_HTTPS_UPGRADE_DOMAINS = [
    "web.archive.org",
    "archive.org",
    "en.wikipedia.org",
    "wikidata.org",
    "commons.wikimedia.org",
    "doi.org",
    "dx.doi.org",
    "pubmed.ncbi.nlm.nih.gov",
    "ncbi.nlm.nih.gov",
]

_NONE_VALUES = {"none", "n/a", "-"}

_URL_FIELDS = ["url", "archive-url", "chapter-url", "conference-url", "article-url"]

_DEPRECATED_REF_PARAMS = ("month", "day", "coauthors", "co-author")

_PLACEHOLDER_TITLES = {"archived copy", "title", "untitled", "no title"}

# Text parameters that should not contain external URLs
_TEXT_PARAMS = {
    "title",
    "script-title",
    "trans-title",
    "chapter",
    "trans-chapter",
    "publisher",
    "journal",
    "work",
    "website",
    "newspaper",
    "magazine",
    "series",
    "department",
    "type",
    "description",
    "quote",
    "others",
    "edition",
}


class CleanupModule(CitationModule):
    """Fix common CS1/CS2 template maintenance issues."""

    name = "cleanup"
    description = "Fix CS1/CS2 maintenance issues"

    @staticmethod
    def _fix_isbn(raw: str) -> str | None:
        """Validate and normalize an ISBN.

        Returns:
            ISBN-13 (digits only, no hyphens) if valid, None if invalid.
            Converts ISBN-10 to ISBN-13 automatically.
            Accepts ISBN-10 or ISBN-13 with or without hyphens.
        """
        digits = re.sub(r"[^0-9X]", "", raw.upper())
        if len(digits) == 10:
            total = 0
            for i in range(9):
                if not digits[i].isdigit():
                    return None
                total += int(digits[i]) * (10 - i)
            orig_check = digits[9]
            expected: int | str = 11 - (total % 11)
            if expected == 11:
                expected = 0
            elif expected == 10:
                expected = "X"
            if str(expected) != orig_check:
                return None
            isbn13 = "978" + digits[:9]
            total = 0
            for i, ch in enumerate(isbn13):
                w = 1 if i % 2 == 0 else 3
                total += int(ch) * w
            calc_check = (10 - (total % 10)) % 10
            return isbn13 + str(calc_check)
        elif len(digits) == 13:
            total = 0
            for i in range(12):
                if not digits[i].isdigit():
                    return None
                w = 1 if i % 2 == 0 else 3
                total += int(digits[i]) * w
            calc_check = (10 - (total % 10)) % 10
            if int(digits[12]) == calc_check:
                return digits  # return normalized digit-only form
            return None
        return None

    @staticmethod
    def _detect_citation_type(text: str) -> str | None:
        """Detect specific template type for a generic {{citation}} body."""
        # cite thesis: |degree= or |type= containing "thesis"
        if has_field(text, "degree"):
            return "cite thesis"
        tm = re.search(r"\|\s*type\s*=\s*([^|]+)", text)
        if tm and "thesis" in tm.group(1).lower():
            return "cite thesis"

        # cite news: |newspaper=
        if has_field(text, "newspaper"):
            return "cite news"

        # cite magazine: |magazine=
        if has_field(text, "magazine"):
            return "cite magazine"

        # cite journal: |journal=, |bibcode= (arxiv alone can't supply journal)
        if has_field(text, "journal") or has_field(text, "bibcode"):
            return "cite journal"

        # cite web: |website=
        if has_field(text, "website"):
            return "cite web"

        # cite book: |isbn= and no periodical indicators
        # (|work= is excluded — it maps to |title= in cite book)
        if has_field(text, "isbn"):
            for field in ("journal", "website", "newspaper", "magazine"):
                if has_field(text, field):
                    return None
            return "cite book"

        # cite web (fallback): |work= and no other signals
        if has_field(text, "work"):
            return "cite web"

        return None

    def process(self, text: str, context: dict[str, Any]) -> ProcessingResult:
        """Apply CS1/CS2 maintenance fixes to a citation body."""
        changes: dict[str, bool] = {}
        template_type = context.get("template_type", "")
        t = template_type.lower()
        rename_params: dict[str, str] = {}
        drop_params: set[str] = set()

        new_template_type, rename_params = self._detect_template_type(
            text, t, changes, rename_params
        )
        text = self._fix_title_issues(text, changes)
        self._flag_location_no_publisher(text, t, changes)
        text = self._fix_work_with_isbn(text, changes)
        text = self._fix_periodical_conflicts(text, t, changes)
        text = self._fix_url_status(text, changes)
        text = self._fix_page_pages_conflict(text, changes)
        text = self._fix_deprecated_params(text, changes)
        text = self._fix_extra_text_values(text, changes)
        text = self._fix_work_journal_dedup(text, t, changes)
        text = self._fix_year_date_conflict(text, changes)
        text = self._fix_orphan_params(text, changes)
        text = self._fix_empty_params(text, changes)
        rename_params = self._fix_typo_params(text, changes, rename_params)
        text = self._normalize_aliases(text, changes)
        text = self._normalize_template_specific_aliases(text, t, changes)
        text = self._normalize_vancouver_names(text, changes)
        text = self._normalize_issn(text, changes)
        text = self._fix_isbn_param(text, changes)
        text = self._move_url_from_title(text, changes)
        text = self._fix_extra_text_prefixes(text, changes)
        text = self._fix_url_scheme(
            text, changes, upgrade_https=context.get("upgrade_https", True)
        )
        text = self._fix_url_spaces(text, changes)
        text = self._fix_date_ranges(text, changes)
        text = self._fix_style_conflicts(text, changes)
        text = self._fix_orphaned_links(text, changes)
        text = self._fix_archive_warnings(text, changes)
        text = self._fix_id_anomalies(text, changes)
        text = self._fix_deprecated_ref(text, changes)
        text = self._fix_quote_without_title(text, changes)
        text = self._fix_language_issues(text, changes)
        text = self._fix_vauthors(text, changes)
        text = self._remove_conflicting_params(text, changes)
        self._flag_external_links(text, changes)
        text = self._fix_nbsp_values(text, changes)
        text = self._fix_none_values(text, changes)
        self._flag_missing_essentials(text, t, changes)

        return ProcessingResult(
            text=text,
            changes=changes,
            new_template_type=new_template_type,
            rename_params=rename_params,
            drop_params=drop_params,
        )

    @staticmethod
    def _detect_template_type(
        text: str, t: str, changes: dict[str, bool], rename_params: dict[str, str]
    ) -> tuple[str | None, dict[str, str]]:
        """Convert {{citation}} to a specific template type."""
        if t != "citation":
            return None, rename_params
        detected = CleanupModule._detect_citation_type(text)
        if not detected:
            return None, rename_params
        changes["citation-type"] = True
        if detected == "cite book":
            has_work = has_field(text, "work")
            has_title = has_field(text, "title")
            if has_work and has_title:
                rename_params["title"] = "chapter"
            if has_work:
                rename_params["work"] = "title"
            if has_field(text, "place"):
                rename_params["place"] = "location"
            if has_work and has_field(text, "url"):
                rename_params["url"] = "chapter-url"
        elif detected == "cite journal":
            if has_field(text, "work"):
                rename_params["work"] = "journal"
            if has_field(text, "place"):
                rename_params["place"] = "location"
        elif detected == "cite web":
            if has_field(text, "work"):
                rename_params["work"] = "website"
            if has_field(text, "place"):
                rename_params["place"] = "location"
        elif detected in ("cite news", "cite magazine", "cite thesis"):
            if has_field(text, "place"):
                rename_params["place"] = "location"
        return detected, rename_params

    @staticmethod
    def _fix_title_issues(text: str, changes: dict[str, bool]) -> str:
        """Fix missing or placeholder titles."""
        # Empty title: match |title= with nothing after (bracket-aware not needed —
        # an empty value has no nested content).
        empty_title_re = re.compile(r"\|\s*title\s*=\s*(?=\||\}\}|$)")
        new_text, count = empty_title_re.subn("", text)
        if count:
            text = re.sub(r"\|\s*\|", "|", new_text)
            changes["empty-title"] = True
            return text
        title_val = get_field(text, "title")
        if title_val is not None and _ARCHIVED_COPY_PATTERNS.match(title_val.strip()):
            changes["placeholder-title"] = True
        return text

    @staticmethod
    def _flag_location_no_publisher(
        text: str, t: str, changes: dict[str, bool]
    ) -> None:
        """Flag location without publisher in books."""
        if t.startswith("cite book") or t == "citation":
            loc = get_field(text, "location")
            pub = get_field(text, "publisher")
            if loc is not None and pub is None:
                changes["location-no-publisher"] = True

    @staticmethod
    def _fix_work_with_isbn(text: str, changes: dict[str, bool]) -> str:
        """Remove periodical params when ISBN is present."""
        if not has_field(text, "isbn"):
            return text
        for field in ("work", "journal", "website", "newspaper", "magazine"):
            if has_field(text, field):
                text = remove_field(text, field)
                changes["work-with-isbn"] = True
        return text

    @staticmethod
    def _fix_periodical_conflicts(text: str, t: str, changes: dict[str, bool]) -> str:
        """Fix cite web/journal conflicts."""
        if t.startswith("cite web") or t.startswith("cite news"):
            if has_field(text, "journal"):
                text = remove_field(text, "journal")
                changes["periodical-conflict"] = True
            if t.startswith("cite web") and has_field(text, "newspaper"):
                text = remove_field(text, "newspaper")
                changes["periodical-conflict"] = True
        if t.startswith("cite journal") and has_field(text, "work"):
            text = remove_field(text, "work")
            changes["periodical-conflict"] = True
        return text

    @staticmethod
    def _fix_url_status(text: str, changes: dict[str, bool]) -> str:
        """Remove invalid url-status values."""
        status_val = get_field(text, "url-status")
        if status_val is not None and status_val.lower() not in _VALID_URL_STATUS:
            text = remove_field(text, "url-status")
            changes["invalid-url-status"] = True
        return text

    @staticmethod
    def _fix_page_pages_conflict(text: str, changes: dict[str, bool]) -> str:
        """Remove |pages= when |page= is also present."""
        if has_field(text, "page") and has_field(text, "pages"):
            text = remove_field(text, "pages")
            changes["page-pages-conflict"] = True
        return text

    @staticmethod
    def _fix_deprecated_params(text: str, changes: dict[str, bool]) -> str:
        """Remove deprecated parameters via a single combined regex."""
        new_text, count = _DEPRECATED_RE.subn("", text, count=0)
        if count:
            text = re.sub(r"\|\s*\|", "|", new_text)
            changes["deprecated-param"] = True
        return text

    @staticmethod
    def _fix_extra_text_values(text: str, changes: dict[str, bool]) -> str:
        """Strip extra text from volume, issue, page, edition."""
        for field in ("volume", "issue", "number", "edition"):
            val = get_field(text, field)
            if val:
                kind = "issue" if field == "number" else field
                cleaned = CleanupModule._strip_extra_text(val, kind)
                if cleaned != val:
                    text = set_field(text, field, cleaned)
                    changes["extra-text"] = True
        return text

    @staticmethod
    def _fix_work_journal_dedup(text: str, t: str, changes: dict[str, bool]) -> str:
        """Remove duplicate |journal= when |work= is the same value."""
        if t != "citation":
            return text
        work_val = get_field(text, "work")
        journal_val = get_field(text, "journal")
        if work_val is not None and journal_val is not None and work_val == journal_val:
            text = remove_field(text, "journal")
            changes["work-journal-dedup"] = True
        return text

    @staticmethod
    def _fix_year_date_conflict(text: str, changes: dict[str, bool]) -> str:
        """Remove |year= when |date= is present."""
        if get_field(text, "date") is not None and get_field(text, "year") is not None:
            text = remove_field(text, "year")
            changes["year-date-conflict"] = True
        return text

    @staticmethod
    def _fix_orphan_params(text: str, changes: dict[str, bool]) -> str:
        """Remove access-date/doi-broken-date without their parent param."""
        if has_field(text, "access-date") and not has_field(text, "url"):
            text = remove_field(text, "access-date")
            changes["orphan-access-date"] = True
        if has_field(text, "doi-broken-date") and not has_field(text, "doi"):
            text = remove_field(text, "doi-broken-date")
            changes["orphan-doi-broken-date"] = True
        return text

    @staticmethod
    def _fix_empty_params(text: str, changes: dict[str, bool]) -> str:
        """Remove parameters with empty values (single-pass)."""
        empty_re = re.compile(r"\|\s*([^=|}]+?)\s*=\s*(?=\||\}\}|$)")
        new_text, count = empty_re.subn("", text)
        if count:
            text = re.sub(r"\|\s*\|", "|", new_text)
            changes["empty-param"] = True
        return text

    @staticmethod
    def _fix_typo_params(
        text: str, changes: dict[str, bool], rename_params: dict[str, str]
    ) -> dict[str, str]:
        """Fix common parameter name typos via a single combined scan."""
        typos = [t for t, c in _TYPO_MAP.items() if t != c]
        if not typos:
            return rename_params
        typo_pattern = re.compile(
            r"\|\s*(" + "|".join(re.escape(t) for t in typos) + r")\s*="
        )
        for m in typo_pattern.finditer(text):
            name = m.group(1).strip().lower()
            correct = _TYPO_MAP.get(name)
            if correct and name != correct:
                rename_params[name] = correct
                changes["typo-param"] = True
        return rename_params

    @staticmethod
    def _flag_external_links(text: str, changes: dict[str, bool]) -> None:
        """Flag external URLs in text parameters."""
        for param in _TEXT_PARAMS:
            val = get_field(text, param)
            if val and re.search(r"https?://", val, re.IGNORECASE):
                changes["external-link"] = True
                break

    @staticmethod
    def _fix_isbn_param(text: str, changes: dict[str, bool]) -> str:
        """Validate and normalize ISBN, convert ISBN-10 to ISBN-13."""
        isbn_val = get_field(text, "isbn")
        if not isbn_val:
            return text
        fixed = CleanupModule._fix_isbn(isbn_val)
        if fixed is None:
            changes["invalid-isbn"] = True
        elif fixed != "".join(c for c in isbn_val if c not in "- "):
            display = CleanupModule._format_isbn_display(fixed)
            if display != isbn_val:
                text = set_field(text, "isbn", display)
                changes["isbn-normalized"] = True
        return text

    @staticmethod
    def _format_isbn_display(isbn13: str) -> str:
        """Hyphenate a 13-digit ISBN for display (mirrors TS formatIsbnDisplay).

        Uses the deterministic fallback grouping from TS
        ``formatIsbnDisplay``: 978-0-306-40615-7 style.
        """
        if len(isbn13) != 13:
            return isbn13
        return (
            f"{isbn13[0:3]}-{isbn13[3:4]}-{isbn13[4:7]}-"
            f"{isbn13[7:12]}-{isbn13[12:13]}"
        )

    @staticmethod
    def _normalize_aliases(text: str, changes: dict[str, bool]) -> str:
        """Normalize deprecated/alias parameter names to canonical form.

        Mirrors TS normalizeAliases + normalizeDeadurl: when both alias and
        canonical exist, the alias is removed; otherwise the alias is renamed.
        deadurl=yes/y/true → url-status=dead (when absent), then removed.
        """
        # deadurl handling
        deadurl_m = re.search(r"\|\s*deadurl\s*=\s*([^|}]+)", text, re.IGNORECASE)
        if deadurl_m:
            v = deadurl_m.group(1).strip().lower()
            if v in ("yes", "y", "true") and not has_field(text, "url-status"):
                text = add_field(text, "url-status", "dead")
            text = remove_field(text, "deadurl")
            changes["deadurl-to-url-status"] = True

        for alias, canonical in _PARAM_ALIASES.items():
            if not has_field(text, alias):
                continue
            if has_field(text, canonical):
                text = remove_field(text, alias)
                changes[f"removed-duplicate-{alias}"] = True
            else:
                m = re.search(
                    r"\|\s*" + re.escape(alias) + r"\s*=\s*([^|}]+)", text, re.I
                )
                if m:
                    value = m.group(1).strip()
                    text = remove_field(text, alias)
                    text = add_field(text, canonical, value)
                    changes[f"alias-{alias}-to-{canonical}"] = True
        return text

    @staticmethod
    def _normalize_template_specific_aliases(
        text: str, t: str, changes: dict[str, bool]
    ) -> str:
        """number → issue for periodical templates only (TS parity).

        In cite techreport / cite patent, |number= has a different meaning.
        """
        periodical_types = [
            "cite journal",
            "cite magazine",
            "cite news",
            "cite encyclopedia",
        ]
        is_periodical = t in periodical_types
        has_periodical_param = (
            has_field(text, "journal")
            or has_field(text, "newspaper")
            or has_field(text, "magazine")
        )
        if not (is_periodical or (t == "citation" and has_periodical_param)):
            return text
        if has_field(text, "number"):
            if not has_field(text, "issue"):
                m = re.search(r"\|\s*number\s*=\s*([^|}]+)", text, re.I)
                if m:
                    text = remove_field(text, "number")
                    text = add_field(text, "issue", m.group(1).strip())
                    changes["alias-number-to-issue"] = True
            else:
                text = remove_field(text, "number")
                changes["removed-duplicate-number"] = True
        return text

    @staticmethod
    def _normalize_vancouver_names(text: str, changes: dict[str, bool]) -> str:
        """Split \"Last, First\" values in last# fields (TS parity).

        Wikipedia flags this as \"Vancouver style error: name in name N\".
        Skips org-looking continuations (multi-word given names).
        """
        for i in range(0, 10):
            suffix = "" if i == 0 else str(i)
            last_key = f"last{suffix}"
            first_key = f"first{suffix}"
            val = get_field(text, last_key)
            if not val:
                continue
            comma_idx = val.find(",")
            if comma_idx == -1:
                continue
            after_comma = val[comma_idx + 1 :].strip()
            if not after_comma:
                continue
            words = after_comma.split()
            all_upper = all(
                re.fullmatch(r"[A-Z]\.?", w)
                or re.fullmatch(r"[A-Z]{1,4}", w.replace(".", ""))
                for w in words
            )
            is_single_given = len(words) == 1 and re.fullmatch(
                r"[A-Z][a-z]+", after_comma
            )
            looks_like_name = (
                all_upper
                or is_single_given
                or (
                    len(words) <= 2
                    and all(re.fullmatch(r"[A-Z][a-z]*\.?", w) for w in words)
                )
            )
            if not looks_like_name:
                continue
            surname = val[:comma_idx].strip()
            given = after_comma
            if surname and given and not has_field(text, first_key):
                text = remove_field(text, last_key)
                text = add_field(text, last_key, surname)
                text = add_field(text, first_key, given)
                changes[f"vancouver-split-last{suffix}"] = True
        return text

    @staticmethod
    def _normalize_issn(text: str, changes: dict[str, bool]) -> str:
        """Normalize ISSN values: hyphenate, handle multi-ISSN (TS parity)."""
        issn_val = get_field(text, "issn")
        if not issn_val:
            return text
        tokens = [t.strip() for t in re.split(r"[;,]", issn_val) if t.strip()]
        if not tokens:
            text = remove_field(text, "issn")
            changes["removed-invalid-issn"] = True
            return text
        normed = []
        valid = True
        for t in tokens:
            clean = t.replace("-", "")
            if re.fullmatch(r"\d{7}[\dX]", clean, re.IGNORECASE):
                normed.append(f"{clean[:4]}-{clean[4:]}")
            else:
                valid = False
                break
        if valid:
            joined = "; ".join(normed)
            if joined != issn_val:
                text = set_field(text, "issn", joined)
                changes["issn-normalized"] = True
        else:
            text = remove_field(text, "issn")
            changes["removed-invalid-issn"] = True
        return text

    @staticmethod
    def _move_url_from_title(text: str, changes: dict[str, bool]) -> str:
        """title that is a bare URL → |url= (TS moveUrlFromTitle parity)."""
        title_val = get_field(text, "title")
        if title_val and re.match(r"^https?://", title_val, re.IGNORECASE):
            text = remove_field(text, "title")
            text = add_field(text, "url", title_val)
            changes["title-to-url"] = True
        return text

    @staticmethod
    def _fix_extra_text_prefixes(text: str, changes: dict[str, bool]) -> str:
        """Strip Vol./No./pp. style prefixes (TS cleanPrefixes parity)."""
        rules = [
            ("volume", r"^(?:(?:Vol|vol|VOL)\.?|Volume|volume|V\.|v\.)\s*"),
            (
                "pages",
                r"^(?:(?:pp|PP|Pp)\.?|(?:p|P)\.?|Pages?|pages?)\s*",
            ),
            (
                "issue",
                r"^(?:(?:No|no|NO)\.?|Issue|issue|#|Number|number|Iss\.?)\s*",
            ),
        ]
        for field_name, pattern in rules:
            val = get_field(text, field_name)
            if val:
                cleaned = re.sub(pattern, "", val, flags=re.IGNORECASE)
                if cleaned != val:
                    text = set_field(text, field_name, cleaned)
                    key = (
                        "cleaned-volume"
                        if field_name == "volume"
                        else "cleaned-pages"
                        if field_name == "pages"
                        else "cleaned-issue"
                    )
                    changes[key] = True
        # edition trailing suffix
        ed_val = get_field(text, "edition")
        if ed_val:
            cleaned = re.sub(
                r"\s*(?:edition|Edition|ed\.|ed|Ed\.|Ed)\s*$", "", ed_val
            )
            if cleaned != ed_val:
                text = set_field(text, "edition", cleaned)
                changes["cleaned-edition"] = True
        return text

    @staticmethod
    def _fix_url_scheme(
        text: str, changes: dict[str, bool], upgrade_https: bool = True
    ) -> str:
        """Prepend https:// when a URL field has no scheme; upgrade known
        HTTP-capable domains from http:// to https:// (TS fixUrlScheme)."""
        for field_name in _URL_FIELDS:
            val = get_field(text, field_name)
            if not val:
                continue
            if not re.match(r"^https?://", val, re.IGNORECASE):
                if not re.match(r"^\w+://", val):
                    text = set_field(text, field_name, "https://" + val)
                    changes[f"fixed-url-scheme-{field_name}"] = True
            elif upgrade_https:
                for domain in _HTTPS_UPGRADE_DOMAINS:
                    pattern = re.compile(
                        "^http://" + re.escape(domain), re.IGNORECASE
                    )
                    if pattern.match(val):
                        text = set_field(
                            text,
                            field_name,
                            pattern.sub("https://" + domain, val),
                        )
                        changes[f"upgraded-http-to-https-{domain}"] = True
                        break
        return text

    @staticmethod
    def _fix_url_spaces(text: str, changes: dict[str, bool]) -> str:
        """Replace whitespace in URL fields with %20 (TS fixUrlSpaces)."""
        for field_name in _URL_FIELDS + ["doi"]:
            val = get_field(text, field_name)
            if val and " " in val:
                text = set_field(text, field_name, re.sub(r"\s+", "%20", val))
                changes[f"fixed-url-spaces-{field_name}"] = True
        return text

    @staticmethod
    def _fix_date_ranges(text: str, changes: dict[str, bool]) -> str:
        """Validate |date= ranges: impossible calendar dates are removed,
        suspicious years flagged (TS validateDateRanges parity)."""
        date_val = get_field(text, "date")
        if not date_val:
            return text
        m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", date_val)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if not is_valid_calendar_date(y, mo, d):
                text = remove_field(text, "date")
                changes["invalid-day"] = True
        m = re.match(r"^(\d{1,2})\s+(\w+)\s+(\d{4})$", date_val)
        month_first = re.match(r"^(\w+)\s+(\d{1,2}),?\s+(\d{4})$", date_val)
        if m:
            day, month_name, y = int(m.group(1)), m.group(2), int(m.group(3))
            idx = month_index(month_name)
            if (
                day < 1
                or day > 31
                or (idx is not None and not is_valid_calendar_date(y, idx, day))
            ):
                text = remove_field(text, "date")
                changes["invalid-day"] = True
        elif month_first:
            day, month_name, y = (
                int(month_first.group(2)),
                month_first.group(1),
                int(month_first.group(3)),
            )
            idx = month_index(month_name)
            if (
                day < 1
                or day > 31
                or (idx is not None and not is_valid_calendar_date(y, idx, day))
            ):
                text = remove_field(text, "date")
                changes["invalid-day"] = True
        year_m = re.search(r"(\d{4})", date_val)
        if year_m:
            year = int(year_m.group(1))
            if year < 1000 or year > datetime.now().year + 5:
                changes["suspicious-year"] = True
        return text

    @staticmethod
    def _fix_style_conflicts(text: str, changes: dict[str, bool]) -> str:
        """vauthors-with-last / author-and-last style conflicts (TS parity)."""
        if has_field(text, "vauthors"):
            for i in range(0, 10):
                s = "" if i == 0 else str(i + 1)
                if has_field(text, f"last{s}"):
                    changes["vauthors-with-last"] = True
                    break
        for i in range(1, 10):
            if has_field(text, f"last{i}") and has_field(text, "author"):
                changes["author-and-last"] = True
                break
        return text

    @staticmethod
    def _fix_orphaned_links(text: str, changes: dict[str, bool]) -> str:
        """Orphaned *-link params without their source param (TS parity)."""
        if has_field(text, "author-link") and not (
            has_field(text, "author")
            or has_field(text, "last")
            or has_field(text, "last1")
        ):
            changes["orphan-author-link"] = True
        if has_field(text, "translator-link") and not has_field(text, "translator"):
            changes["orphan-translator-link"] = True
        if has_field(text, "series-link") and not has_field(text, "series"):
            changes["orphan-series-link"] = True
        if has_field(text, "contributor-link") and not has_field(
            text, "contributor"
        ):
            changes["orphan-contributor-link"] = True
        return text

    @staticmethod
    def _fix_archive_warnings(text: str, changes: dict[str, bool]) -> str:
        """dead-without-archive / archive-without-url (TS parity)."""
        if get_field(text, "url-status") == "dead" and not has_field(
            text, "archive-url"
        ):
            changes["dead-without-archive"] = True
        if has_field(text, "archive-url") and not has_field(text, "url"):
            changes["archive-without-url"] = True
        return text

    @staticmethod
    def _fix_id_anomalies(text: str, changes: dict[str, bool]) -> str:
        """pmc-without-pmid / non-numeric ids (TS parity)."""
        if has_field(text, "pmc") and not has_field(text, "pmid"):
            changes["pmc-without-pmid"] = True
        pmid_val = get_field(text, "pmid")
        if pmid_val and not pmid_val.isdigit():
            changes["non-numeric-pmid"] = True
        pmc_val = get_field(text, "pmc")
        if (
            pmc_val
            and not re.match(r"^PMC\d+$", pmc_val, re.I)
            and not pmc_val.isdigit()
        ):
            changes["non-numeric-pmc"] = True
        return text

    @staticmethod
    def _fix_deprecated_ref(text: str, changes: dict[str, bool]) -> str:
        """ref=harv is deprecated (TS parity)."""
        ref_val = get_field(text, "ref")
        if ref_val == "harv":
            text = remove_field(text, "ref")
            changes["deprecated-ref-harv"] = True
        return text

    @staticmethod
    def _fix_quote_without_title(text: str, changes: dict[str, bool]) -> str:
        """quote without title (TS parity)."""
        if has_field(text, "quote") and not has_field(text, "title"):
            changes["quote-without-title"] = True
        return text

    @staticmethod
    def _fix_language_issues(text: str, changes: dict[str, bool]) -> str:
        """Remove redundant English |language= values (TS parity)."""
        lang_val = get_field(text, "language")
        if lang_val:
            lang = lang_val.strip().lower()
            if lang in ("en", "english") or lang.startswith("en-"):
                text = remove_field(text, "language")
                changes["redundant-english-language"] = True
        return text

    @staticmethod
    def _fix_vauthors(text: str, changes: dict[str, bool]) -> str:
        """Fix vauthors punctuation and extract wikilinks → author-link (TS parity).

        - [[Ernst Kretschmer]] → strip brackets, set author-link
        - \"Smith J.\" → \"Smith J\" (strip trailing dots)
        - \"Smith J A\" → \"Smith JA\" (collapse spaced initials)
        """
        vauthors_val = get_field(text, "vauthors")
        if not vauthors_val:
            return text
        wiki_link_m = re.search(r"\[\[([^\]]*)\]\]", vauthors_val)
        clean = re.sub(r"\[\[([^\]]*)\]\]", r"\1", vauthors_val).strip()
        clean = re.sub(r"\.(?=[,\s]|$)", "", clean)
        clean = re.sub(r"\b([A-Z])\s+(?=[A-Z](?:,|\s|$))", r"\1", clean)
        if clean != vauthors_val or wiki_link_m:
            text = set_field(text, "vauthors", clean)
            changes["fixed-vauthors-punctuation"] = True
        if wiki_link_m:
            link_target = wiki_link_m.group(1).strip()
            if link_target and not has_field(text, "author-link"):
                text = add_field(text, "author-link", link_target)
                changes["vauthors-wikilink-to-author-link"] = True
        return text

    @staticmethod
    def _remove_conflicting_params(text: str, changes: dict[str, bool]) -> str:
        """Additional conflicting param removals (TS removeConflictingParams)."""
        if has_field(text, "archive-date") and not has_field(text, "archive-url"):
            text = remove_field(text, "archive-date")
            changes["orphan-archive-date"] = True
        if has_field(text, "location") and has_field(text, "place"):
            text = remove_field(text, "place")
            changes["location-place-conflict"] = True
        if has_field(text, "work") and has_field(text, "website"):
            text = remove_field(text, "work")
            changes["work-website-conflict"] = True
        if has_field(text, "vauthors") and (
            has_field(text, "last") or has_field(text, "last1")
        ):
            text = remove_field(text, "vauthors")
            changes["vauthors-last-conflict"] = True
        if has_field(text, "author") and (
            has_field(text, "last") or has_field(text, "last1")
        ):
            text = remove_field(text, "author")
            changes["author-last-conflict"] = True
        if has_field(text, "author") and has_field(text, "vauthors"):
            text = remove_field(text, "vauthors")
            changes["author-vauthors-conflict"] = True
        return text

    @staticmethod
    def check_essential_params(text: str) -> list[str]:
        """Return list of missing essential params (TS checkEssentialParams)."""
        warnings = []
        if not has_field(text, "title"):
            warnings.append("missing-title")
        if not has_field(text, "date") and not has_field(text, "year"):
            warnings.append("missing-date")
        if not has_field(text, "url") and not has_field(text, "doi"):
            warnings.append("missing-url-or-doi")
        source_fields = [
            "journal",
            "work",
            "newspaper",
            "magazine",
            "website",
            "publisher",
            "isbn",
        ]
        if not any(has_field(text, f) for f in source_fields):
            warnings.append("missing-source")
        return warnings

    @staticmethod
    def cleanup_body(body: str) -> str:
        """Normalize whitespace/pipes in a citation body (TS cleanupCitationBody)."""
        return (
            re.sub(r"\t+", " ", body)
            .replace("  ", " ")
            .replace("||", "|")
            .replace(" \n", "\n")
            .replace("\n\n\n", "\n\n")
            .strip()
        )

    @staticmethod
    def detect_duplicates(citations: list[dict[str, str]]) -> list[str]:
        """Return duplicate DOI/PMID warnings (TS detectDuplicates)."""
        warnings = []
        doi_count: dict[str, int] = {}
        pmid_count: dict[str, int] = {}
        for c in citations:
            doi = c.get("doi")
            pmid = c.get("pmid")
            if doi:
                n = doi_count.get(doi, 0) + 1
                if n == 2:
                    warnings.append(f"duplicate-{doi}")
                doi_count[doi] = n
            if pmid:
                n = pmid_count.get(pmid, 0) + 1
                if n == 2:
                    warnings.append(f"duplicate-{pmid}")
                pmid_count[pmid] = n
        return warnings

    @staticmethod
    def _fix_nbsp_values(text: str, changes: dict[str, bool]) -> str:
        """Replace no-break spaces (\\u00A0) with regular spaces (single-pass)."""

        def _replace_nbsp(m: re.Match[str]) -> str:
            name = m.group(1).strip()
            val = m.group(2)
            if "\u00a0" in val:
                changes["nbsp-fix"] = True
                fixed_val = val.replace("\u00a0", " ")
                return f"| {name.lower()} = {fixed_val}"
            return m.group(0)

        return re.sub(
            r"\|\s*([^=]+?)\s*=\s*([^|]+)",
            _replace_nbsp,
            text,
        )

    @staticmethod
    def _fix_none_values(text: str, changes: dict[str, bool]) -> str:
        """Remove parameters with literal 'None' values (single-pass)."""
        new_text, count = re.subn(
            r"\|\s*[^=|}]+?\s*=\s*None\s*(?=\||\}\})",
            "",
            text,
            flags=re.IGNORECASE,
        )
        if count:
            text = re.sub(r"\|\s*\|", "|", new_text)
            changes["none-value"] = True
        return text

    @staticmethod
    def _flag_missing_essentials(text: str, t: str, changes: dict[str, bool]) -> None:
        """Flag missing essential parameters."""
        if not has_field(text, "title"):
            changes["missing-title"] = True
        if not has_field(text, "date") and not has_field(text, "year"):
            changes["missing-date"] = True
        if t.startswith("cite web") and not has_field(text, "url"):
            changes["missing-url"] = True
        if t.startswith("cite book") and not has_field(text, "publisher"):
            changes["missing-publisher"] = True

    _STRIP_LEADING = re.compile(
        r"^(vol\.?\s*|volume\s*|v\.\s*|no\.?\s*|number\s*|issue\s*|"
        r"p\.\s*|pp\.\s*|page\s*|pages\s*|ed\.?\s*|edition\s*)",
        re.IGNORECASE,
    )
    _STRIP_TRAILING = re.compile(
        r"\s*(vol\.?|volume|no\.?|number|issue|p\.|pp\.|"
        r"page|pages|ed\.?|edition)\s*$",
        re.IGNORECASE,
    )

    @staticmethod
    def _strip_extra_text(value: str, field: str) -> str:
        v = value.strip()
        v = CleanupModule._STRIP_LEADING.sub("", v).strip()
        v = CleanupModule._STRIP_TRAILING.sub("", v).strip()
        return v
