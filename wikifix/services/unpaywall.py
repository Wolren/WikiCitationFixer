"""Unpaywall API mixin: Open Access URL lookup by DOI."""

from typing import Any, cast

from wikifix.cache import ResponseCache
from wikifix.logger import get_logger
from wikifix.services.base import _ApiClientCoreProtocol

log = get_logger()


class UnpaywallMixin:
    """Unpaywall (api.unpaywall.org) methods.

    Requires self._session, _rate_limit, _cached_get/set, clean_doi.
    """

    def fetch_unpaywall(
        self: _ApiClientCoreProtocol, doi: str, email: str | None = None
    ) -> dict[str, Any] | None:
        """Return the Unpaywall record for *doi*, or None.

        Unpaywall requires a real contact email (its terms of service);
        falls back to the configured CrossRef email.
        """
        doi = self.clean_doi(doi)
        email = email or self.config.crossref_email
        if not email:
            log.debug("  Unpaywall skipped: no contact email configured")
            return None
        cache_key = ResponseCache.make_key("unpaywall", "oa", doi, email)
        if self._cached_present(cache_key):
            return cast(dict[str, Any], self._cached_get(cache_key))
        self._rate_limit("unpaywall", self.config.unpaywall_delay)
        try:
            resp = self._session.get(
                f"https://api.unpaywall.org/v2/{doi}?email={email}",
                timeout=10,
            )
            if resp.ok:
                data = cast(dict[str, Any], resp.json())
                self._cached_set(cache_key, data)
                return data
        except Exception as e:
            log.warning("  Unpaywall fetch failed for DOI %s: %s", doi, e)
        self._cached_set_negative(cache_key)
        return None

    def doi_is_oa_unpaywall(
        self: _ApiClientCoreProtocol, doi: str, email: str | None = None
    ) -> bool:
        """True when Unpaywall reports the DOI as open access."""
        data = self.fetch_unpaywall(doi, email)
        if not data:
            return False
        return bool(data.get("is_oa") and data.get("best_oa_location", {}).get("url"))
