"""Semantic Scholar API mixin: DOI→S2CID."""

from typing import cast

from wikifix.cache import ResponseCache
from wikifix.logger import get_logger
from wikifix.services.base import _ApiClientCoreProtocol

log = get_logger()


class SemanticScholarMixin:
    """Semantic Scholar API methods.

    Requires self._session, _rate_limit, _cached_get/set, clean_doi.
    """

    def doi_to_s2cid(self: _ApiClientCoreProtocol, doi: str) -> str | None:
        doi = self.clean_doi(doi)
        cache_key = ResponseCache.make_key("semantic", "s2cid", doi)
        if self._cached_present(cache_key):
            return cast(str, self._cached_get(cache_key))
        self._rate_limit("semantic_scholar", self.config.semantic_scholar_delay)
        headers = {}
        if self.config.semantic_scholar_api_key:
            headers["x-api-key"] = self.config.semantic_scholar_api_key
        try:
            resp = self._session.get(
                f"https://api.semanticscholar.org/v1/paper/{doi}",
                headers=headers or None,
                timeout=10,
            )
            if resp.ok:
                val = resp.json().get("paperId")
                self._cached_set(cache_key, val)
                return cast(str | None, val)
        except Exception as e:
            log.warning("  S2CID fetch failed for DOI %s: %s", doi, e)
        self._cached_set_negative(cache_key)
        return None
