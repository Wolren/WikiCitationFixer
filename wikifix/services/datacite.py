"""DataCite API mixin: DOI→authors and full metadata.

The DataCite REST API (api.datacite.org/dois/{doi}) is JSON:API — everything
lives under ``data.attributes``. Mirrors the TS ``src/lib/api.ts``
``mapDataCiteAttributes`` mapping to Crossref-shaped fields so the expand
module can use DataCite as a fallback source.
"""

from typing import Any, cast

from wikifix.cache import ResponseCache
from wikifix.logger import get_logger
from wikifix.services.base import _ApiClientCoreProtocol

log = get_logger()

# DataCite resourceTypeGeneral → CSL/Crossref type mapping (TS DATACITE_TYPE_MAP)
_DATACITE_TYPE_MAP = {
    "JournalArticle": "journal-article",
    "Book": "book",
    "BookChapter": "book-chapter",
    "Dissertation": "dissertation",
    "Report": "report",
    "ConferenceProceeding": "proceedings-article",
    "Dataset": "dataset",
    "Preprint": "posted-content",
    "Text": "posted-content",
    "Software": "other",
    "Other": "other",
}


def _map_datacite_attributes(attrs: dict[str, Any]) -> dict[str, Any]:
    """Map DataCite JSON:API attributes to Crossref-shaped fields (TS parity).

    Returns a dict with Crossref-like keys:
        DOI, title[], container-title[], publisher, publicationYear,
        published-online{date-parts}, author[{given,family}], type,
        ISSN[], volume, issue, page, language
    """
    issued = None
    for d in attrs.get("dates", []) or []:
        if d.get("dateType") == "Issued":
            issued = d.get("date")
            break
    date_parts: list[int] = []
    if issued:
        date_parts = [int(x) for x in issued.split("-") if x.isdigit()]
    container = attrs.get("container", {}) or {}
    container_title = container.get("title")
    result: dict[str, Any] = {}
    if attrs.get("doi"):
        result["DOI"] = attrs["doi"]
    titles = [t.get("title") for t in (attrs.get("titles") or []) if t.get("title")]
    if titles:
        result["title"] = titles
    if container_title:
        result["container-title"] = [container_title]
    if attrs.get("publisher"):
        result["publisher"] = attrs["publisher"]
    if attrs.get("publicationYear"):
        result["publicationYear"] = attrs["publicationYear"]
    if date_parts:
        result["published-online"] = {"date-parts": [date_parts]}
    authors = []
    for c in attrs.get("creators", []) or []:
        family = c.get("familyName", "")
        given = c.get("givenName", "")
        if family or given:
            authors.append({"given": given, "family": family})
    if authors:
        result["author"] = authors
    resource_type = (attrs.get("types") or {}).get("resourceTypeGeneral")
    if resource_type:
        result["type"] = _DATACITE_TYPE_MAP.get(resource_type)
    if container.get("identifierType") == "ISSN" and container.get("identifier"):
        result["ISSN"] = [container["identifier"]]
    if container.get("volume"):
        result["volume"] = str(container["volume"])
    if container.get("issue"):
        result["issue"] = str(container["issue"])
    if container.get("firstPage"):
        page = container["firstPage"]
        if container.get("lastPage"):
            page += "-" + container["lastPage"]
        result["page"] = page
    if attrs.get("language"):
        result["language"] = attrs["language"]
    return result


class DataCiteMixin:
    """DataCite API methods.

    Requires self._session, _rate_limit, _cached_get/set, clean_doi.
    """

    def fetch_datacite(
        self: _ApiClientCoreProtocol, doi: str
    ) -> dict[str, Any] | None:
        """Return full DataCite metadata mapped to Crossref-shaped fields."""
        doi = self.clean_doi(doi)
        cache_key = ResponseCache.make_key("datacite", "metadata", doi)
        if self._cached_present(cache_key):
            return cast(dict[str, Any], self._cached_get(cache_key))
        self._rate_limit("datacite", self.config.datacite_delay)
        try:
            resp = self._session.get(
                f"https://api.datacite.org/dois/{doi}",
                timeout=10,
            )
            if resp.ok:
                data = resp.json()
                attrs = data.get("data", {}).get("attributes", {})
                mapped = _map_datacite_attributes(attrs)
                self._cached_set(cache_key, mapped)
                return mapped
        except Exception as e:
            log.warning("  DataCite fetch failed for DOI %s: %s", doi, e)
        self._cached_set_negative(cache_key)
        return None

    def doi_to_authors_datacite(
        self: _ApiClientCoreProtocol, doi: str
    ) -> list[tuple[str, str]]:
        doi = self.clean_doi(doi)
        cache_key = ResponseCache.make_key("datacite", "authors", doi)
        if self._cached_present(cache_key):
            return cast(list[tuple[str, str]], self._cached_get(cache_key))
        self._rate_limit("datacite", self.config.datacite_delay)
        try:
            resp = self._session.get(
                f"https://api.datacite.org/dois/{doi}",
                timeout=10,
            )
            if resp.ok:
                data = resp.json()
                attrs = data.get("data", {}).get("attributes", {})
                creators = attrs.get("creators", [])
                result: list[tuple[str, str]] = []
                for c in creators:
                    family = c.get("familyName", "")
                    given = c.get("givenName", "")
                    if family:
                        result.append((family, given))
                    elif c.get("name"):
                        name = c["name"]
                        if ", " in name:
                            parts = name.split(", ", 1)
                            result.append((parts[0].strip(), parts[1].strip()))
                        else:
                            result.append((name, ""))
                self._cached_set(cache_key, result)
                return result
        except Exception as e:
            log.warning("  DataCite fetch failed for DOI %s: %s", doi, e)
        self._cached_set_negative(cache_key)
        return []
