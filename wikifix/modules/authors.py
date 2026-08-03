"""
Author formatting module.

Supports two directions:
    - Vancouver → normal  (|vauthors= → |last=/|first=)  [default]
    - Normal → Vancouver  (|last=/|first= → |vauthors=)

The direction is controlled by the ``author_style`` context key:
    ``"normal"`` (default) → expand vauthors into last/first pairs
    ``"vancouver"``        → collapse last/first into a single vauthors field

Mirrors the TS ``src/lib/authors.ts`` utilities for cross-implementation parity:
    - ORG_PREFIXES detection (organizations are kept out of vauthors conversion)
    - Multi-word surname parsing (walks backwards from the end for initials)
    - Bracket-aware vauthors extraction/removal (respects [[links]] and {{templates}})
    - collapseInitials (run-together initials like "CA", "JT")
    - skipOrgAuthors option for Normal → Vancouver
    - enrichLastfirst only replaces when the abbreviated given name is ≤ 3 chars

Diagnostic-only checks (flag issues without modifying):
    - Multiple names in a single |lastN=|firstN= field
    - Numeric author names (OCLC import artifacts)
    - Generic/placeholder author names
    - |others= duplicating author/editor names
"""

import re
import unicodedata
from typing import Any

from wikifix.base import CitationModule
from wikifix.config import ProcessingResult
from wikifix.logger import get_logger

log = get_logger()


def _param_re(name: str) -> str:
    """Return regex for ``| name = value`` with optional whitespace."""
    return r"\|\s*" + re.escape(name) + r"\s*=\s*([^\|}]+)"


# Generic/placeholder names that should be flagged
_GENERIC_NAMES = {
    "anonymous",
    "anon",
    "author",
    "authors",
    "editor",
    "editors",
    "translator",
    "translators",
    "unknown",
    "n/a",
    "na",
    "none",
    "not applicable",
    "placeholder",
    "to be announced",
    "tba",
    "tbd",
}

# Separators that indicate multiple names crammed into one field
_MULTI_NAME_SEP = re.compile(r";\s*|\s+and\s+|\s*&\s*")

# Prefixes indicating an organization rather than a person name in vauthors.
# Mirrors TS src/lib/authors.ts ORG_PREFIXES.
_ORG_PREFIXES = [
    # Government / intergovernmental
    "united states ",
    "u.s. ",
    "us ",
    "federal ",
    "national ",
    "government of ",
    "department of ",
    "office of ",
    "bureau of ",
    "ministry of ",
    "agency for ",
    "administration of ",
    "authority of ",
    "board of ",
    "commission of ",
    "committee on ",
    "council of ",
    "panel on ",
    "task force on ",
    "centers for ",
    "centre for ",
    "institute of ",
    "institute for ",
    "national institute of ",
    "national institutes of ",
    "national academy of ",
    "national research ",
    "national science ",
    "national health ",
    "european ",
    "european union ",
    "european commission ",
    "european parliament ",
    "european court of ",
    "european agency for ",
    "royal ",
    "her majesty's ",
    # International
    "united nations ",
    "world health ",
    "world bank ",
    "world trade ",
    "world meteorological ",
    "world intellectual property ",
    "world food ",
    "world economic ",
    "world customs ",
    "international ",
    "international labour ",
    "international monetary ",
    "international criminal ",
    "international atomic energy ",
    "international civil aviation ",
    "international maritime ",
    "international organization for ",
    "international organisation for ",
    "organisation for economic ",
    "organization for economic ",
    "north atlantic treaty ",
    # Professional associations & societies
    "american ",
    "british ",
    "canadian ",
    "australian ",
    "german ",
    "french ",
    "japanese ",
    "chinese ",
    "russian ",
    "indian ",
    "dutch ",
    "swiss ",
    "swedish ",
    "norwegian ",
    "danish ",
    "finnish ",
    "association for ",
    "association of ",
    "society for ",
    "society of ",
    "academy of ",
    "college of ",
    "school of ",
    "faculty of ",
    "federation of ",
    "confederation of ",
    "union of ",
    "council for ",
    "council of ",
    "institution of ",
    "institution for ",
    "royal society ",
    "royal college ",
    "royal academy ",
    "american society of ",
    "american academy of ",
    "american association of ",
    "american college of ",
    "american institute of ",
    "british society of ",
    "british academy of ",
    "british association of ",
    "british institute of ",
    "british college of ",
    "canadian society of ",
    "canadian academy of ",
    "european society of ",
    "european academy of ",
    "international society of ",
    "international academy of ",
    "international association of ",
    "international federation of ",
    "world federation of ",
    "world association of ",
    # Universities & research
    "university of ",
    "université de ",
    "universität ",
    "università ",
    "universidad de ",
    "universidade de ",
    "university college ",
    "university hospital ",
    "institute of technology ",
    "institute for ",
    "school of medicine ",
    "school of public ",
    "college of medicine ",
    "college of physicians ",
    "harvard ",
    "stanford ",
    "yale ",
    "oxford ",
    "cambridge ",
    "massachusetts institute of ",
    "california institute of ",
    "johns hopkins ",
    "mayo clinic ",
    "cleveland clinic ",
    # Hospitals & medical
    "hospital of ",
    "general hospital ",
    "university hospital ",
    "children's hospital ",
    "national hospital ",
    "st. ",
    "st ",
    "saint ",
    # Corporations (common in patents & pharma)
    "microsoft ",
    "google ",
    "ibm ",
    "apple ",
    "amazon ",
    "pfizer ",
    "novartis ",
    "roche ",
    "merck ",
    "johnson & johnson ",
    "bayer ",
    "sanofi ",
    "glaxo ",
    "astrazeneca ",
    # Generic organizational
    "committee for ",
    "commission for ",
    "commission on ",
    "conference of ",
    "congress of ",
    "assembly of ",
    "program on ",
    "programme on ",
    "project on ",
    "working group on ",
    "ad hoc ",
    "consortium for ",
    "consortium of ",
    "foundation for ",
    "fund for ",
    "group of ",
    "network of ",
    "coalition for ",
    "taskforce on ",
    "task force on ",
    "australian ",
    "new zealand ",
    "south african ",
    "deutsche ",
    "schweizer ",
    "suisse ",
    "nederlandse ",
]


def _escape_re(s: str) -> str:
    """Escape a string for use in a regex (mirrors TS escapeRe)."""
    return re.escape(s)


def _is_org_name(name: str) -> bool:
    """True when *name* starts with an organization prefix (case-insensitive)."""
    lower = name.strip().lower()
    return any(lower.startswith(pre) for pre in _ORG_PREFIXES)


def _bracket_aware_value(body: str, start: int) -> str:
    """Extract a param value from *start*, respecting [[brackets]] and {{templates}}."""
    val = ""
    depth = 0
    i = start
    while i < len(body):
        ch = body[i]
        nxt = body[i + 1] if i + 1 < len(body) else ""
        if ch == "{" and nxt == "{":
            depth += 1
            val += "{{"
            i += 2
            continue
        if ch == "}" and nxt == "}":
            if depth == 0:
                break
            depth -= 1
            val += "}}"
            i += 2
            continue
        if ch == "[" and nxt == "[":
            depth += 1
            val += "[["
            i += 2
            continue
        if ch == "]" and nxt == "]":
            depth -= 1
            val += "]]"
            i += 2
            continue
        if ch == "|" and depth == 0:
            break
        val += ch
        i += 1
    return val


def _extract_bracket_aware(body: str, param: str) -> str | None:
    """Extract a param value from body, respecting brackets — mirrors TS."""
    m = re.search(r"\|\s*" + _escape_re(param) + r"\s*=\s*", body, re.IGNORECASE)
    if not m:
        return None
    val = _bracket_aware_value(body, m.end()).strip()
    return val or None


def _remove_bracket_aware(body: str, param: str) -> str:
    """Bracket-aware removal of a param from body — mirrors TS removeBracketAware."""
    m = re.search(r"\|\s*" + _escape_re(param) + r"\s*=\s*", body, re.IGNORECASE)
    if not m:
        return body
    end = m.end()
    depth = 0
    i = end
    while i < len(body):
        ch = body[i]
        nxt = body[i + 1] if i + 1 < len(body) else ""
        if ch == "{" and nxt == "{":
            depth += 1
            i += 2
        elif ch == "}" and nxt == "}":
            depth -= 1
            i += 2
        elif ch == "[" and nxt == "[":
            depth += 1
            i += 2
        elif ch == "]" and nxt == "]":
            depth -= 1
            i += 2
        elif ch == "|" and depth == 0:
            end = i
            break
        else:
            end = i + 1
            i += 1
    return body[: m.start()] + body[end:]


class AuthorModule(CitationModule):
    """Convert between Vancouver and normal author styles."""

    name = "authors"
    description = "Convert between Vancouver and normal author styles"

    # ------------------------------------------------------------------
    #  Vancouver → normal helpers
    # ------------------------------------------------------------------

    _VAUTHORS_RE = re.compile(_param_re("vauthors"))

    @staticmethod
    def _normalize_name(name: str) -> str:
        """Strip diacritics for fuzzy matching (Lariviere == Larivière)."""
        return (
            unicodedata.normalize("NFKD", name)
            .encode("ascii", "ignore")
            .decode("ascii")
            .lower()
        )

    @staticmethod
    def parse_vauthors(vauthors: str) -> list[tuple[str, str]]:
        """Parse a vauthors string into (last, initials) pairs.

        Mirrors TS parseVauthors:
        - Organizations (prefix match) are returned as (name, "").
        - Multi-word surnames: walks backwards from the end; trailing
          uppercase words (1-4 chars) are initials, everything before
          them is the surname.
        - ``et al`` parts are skipped.
        """
        if not vauthors or not vauthors.strip():
            return []
        pairs: list[tuple[str, str]] = []
        for part in vauthors.split(","):
            part = part.strip()
            if not part or re.match(r"^et\s+al", part, re.IGNORECASE):
                continue
            if _is_org_name(part):
                pairs.append((part, ""))
                continue
            # Walk backwards from end: trailing uppercase words are initials
            tokens = part.split(" ")
            split_at = -1
            for i in range(len(tokens) - 1, 0, -1):
                candidate = tokens[i].replace(".", "")
                if re.fullmatch(r"[A-Z]{1,4}", candidate):
                    split_at = i
                else:
                    break
            if split_at == -1:
                pairs.append((part, ""))
                continue
            last = " ".join(tokens[:split_at]).strip()
            initials = " ".join(tokens[split_at:]).strip()
            pairs.append((last, initials))
        return pairs

    @staticmethod
    def _parse_vauthors(vauthors: str) -> list[tuple[str, str]]:
        """Alias of :meth:`parse_vauthors` (kept for back-compat)."""
        return AuthorModule.parse_vauthors(vauthors)

    @staticmethod
    def _vauthors_to_lastfirst(
        text: str,
        full_names: list[tuple[str, str]] | None = None,
        max_authors: int = 6,
    ) -> str:
        """Replace |vauthors=... with |lastN=/|firstN= pairs.

        Mirrors TS vauthorsToLastfirst:
        - Bracket-aware extraction/removal of the vauthors param.
        - Full given names are only used when longer than the parsed initials.
        - Trailing periods are stripped from last/first values.

        Args:
            full_names: List of (family, given) from CrossRef to use full given
                names instead of parsed initials.
            max_authors: Cap the number of author pairs output (0 = unlimited).
        """
        vauthors_val = _extract_bracket_aware(text, "vauthors")
        if not vauthors_val:
            return text
        pairs = AuthorModule.parse_vauthors(vauthors_val)
        if not pairs:
            return text

        result = _remove_bracket_aware(text, "vauthors")
        limited = max_authors > 0 and len(pairs) > max_authors
        count = max_authors if limited else len(pairs)

        for i in range(count):
            suffix = "" if i == 0 else str(i + 1)
            ln, fn = pairs[i]
            first_val = fn
            if full_names:
                for full_last, full_given in full_names:
                    if AuthorModule._normalize_name(
                        full_last
                    ) == AuthorModule._normalize_name(ln) and len(full_given) > len(
                        first_val
                    ):
                        first_val = full_given
                        break
            last_val = re.sub(r"\.$", "", ln)
            first_val = re.sub(r"\.+$", "", first_val)
            result += f"|last{suffix}={last_val} |first{suffix}={first_val}"
        if limited:
            result += " |display-authors=etal"
        return result

    # ------------------------------------------------------------------
    #  Normal → Vancouver helpers
    # ------------------------------------------------------------------

    @staticmethod
    def extract_initials(fname: str) -> str:
        """Extract up to two uppercase initials from a given name."""
        if not fname:
            return ""
        return "".join(
            p[0].upper() for p in re.split(r"[\s\-\.]+", fname.strip()) if p
        )[:2]

    @staticmethod
    def collapse_initials(first: str) -> str:
        """Collapse a given name into at most two uppercase initials.

        Mirrors TS collapseInitials:
        - Word-boundary initials: "J. A." → "JA", "John Arthur" → "JA"
        - Run-together initials: "CA" / "JT" (2-3 letters) → kept uppercase
        - Fallback: first character uppercased.
        """
        if not first:
            return ""
        matches = re.findall(r"\b[A-Z](?:\.|\b)", first)
        if matches:
            return "".join(m[0].upper() for m in matches)[:2]
        clean = first.replace(".", "")
        if re.fullmatch(r"[A-Za-z]{2,3}", clean):
            return clean[:2].upper()
        return first[0].upper()

    @staticmethod
    def _get_last_first_pairs(body: str) -> list[tuple[str, str, int]]:
        """Collect (last, first, index) pairs for any |lastN=|firstN= fields.

        Mirrors TS getLastFirstPairs: any index (1-∞), sorted by index.
        """
        last_re = re.compile(
            r"\|\s*(?:last(\d*))\s*=\s*([^|]+?)(?=\s*(?:\||$))", re.IGNORECASE
        )
        first_re = re.compile(
            r"\|\s*(?:first(\d*))\s*=\s*([^|]+?)(?=\s*(?:\||$))", re.IGNORECASE
        )
        last_matches: dict[str, str] = {}
        first_matches: dict[str, str] = {}
        for m in last_re.finditer(body):
            idx = m.group(1) or "1"
            last_matches[idx] = m.group(2).strip()
        for m in first_re.finditer(body):
            idx = m.group(1) or "1"
            first_matches[idx] = m.group(2).strip()
        all_indices = set(last_matches) | set(first_matches)
        pairs: list[tuple[str, str, int]] = []
        for idx in all_indices:
            last = last_matches.get(idx)
            if last is None:
                continue
            first = first_matches.get(idx, "")
            pairs.append((last, first, int(idx)))
        pairs.sort(key=lambda p: p[2])
        return pairs

    @staticmethod
    def _lastfirst_to_vauthors(
        text: str, max_authors: int = 6, skip_org_authors: bool = False
    ) -> str:
        """Replace |last=/|first= pairs with |vauthors=... — mirrors TS.

        Args:
            max_authors: Cap the number of author pairs output (0 = unlimited).
            skip_org_authors: When True, organization authors (prefix-matched)
                are kept in the body and NOT converted to vauthors.
        """
        if re.search(r"\|\s*vauthors\s*=", text):
            return text

        pairs = AuthorModule._get_last_first_pairs(text)
        if not pairs:
            return text

        # Determine which pairs to convert (optionally skip orgs)
        to_convert: list[tuple[str, str, int]] = []
        for p in pairs:
            if skip_org_authors and _is_org_name(p[0]):
                continue
            to_convert.append(p)
        if not to_convert:
            return text

        body = text
        for last, _, idx in to_convert:
            suffix = "" if idx == 1 else str(idx)
            body = re.sub(
                r"\|\s*last" + suffix + r"\s*=\s*[^|]+?\s*(?=\||$)", "", body
            ).strip()
            body = re.sub(
                r"\|\s*first" + suffix + r"\s*=\s*[^|]+?\s*(?=\||$)", "", body
            ).strip()
        body = re.sub(r"\s{2,}", " ", body).strip()
        if body.endswith("|"):
            body = body[:-1].strip()

        limited = max_authors > 0 and len(to_convert) > max_authors
        used = to_convert[:max_authors] if limited else to_convert
        vauthors_parts = []
        for last, first, _ in used:
            last_clean = re.sub(r"\.+$", "", last).strip()
            last_clean = re.sub(
                r"\b([A-Z])\s+(?=[A-Z](?:,\s*|$))", r"\1", last_clean
            ).strip()
            init = AuthorModule.collapse_initials(first)
            vauthors_parts.append(f"{last_clean} {init}" if init else last_clean)
        vauthors = ", ".join(vauthors_parts)

        body = body.rstrip()
        body += f" |vauthors={vauthors}"
        if limited:
            body += ", et al"
        return body

    # ------------------------------------------------------------------
    #  Process
    # ------------------------------------------------------------------

    @staticmethod
    def _enrich_lastfirst(
        text: str, full_names: list[tuple[str, str]], max_authors: int = 6
    ) -> str:
        """Replace abbreviated first names with full names from external sources.

        Mirrors TS enrichLastfirst: only replaces when the existing given name
        is ≤ 3 characters (an abbreviation) and the full name is longer.
        """
        result = text
        for i in range(1, 11):
            suffix = str(i)
            first_re = re.compile(
                r"\|\s*first" + suffix + r"\s*=\s*([^|]+?)(?=\s*(?:\||$))",
                re.IGNORECASE,
            )
            last_re = re.compile(
                r"\|\s*last" + suffix + r"\s*=\s*([^|]+?)(?=\s*(?:\||$))",
                re.IGNORECASE,
            )
            first_match = first_re.search(result)
            last_match = last_re.search(result)
            if not first_match or not last_match:
                continue
            first_val = first_match.group(1).strip()
            last_val = last_match.group(1).strip()
            if len(first_val) <= 3:
                for full_last, full_given in full_names:
                    if AuthorModule._normalize_name(
                        full_last
                    ) == AuthorModule._normalize_name(last_val) and len(
                        full_given
                    ) > len(first_val):
                        start, end = first_match.span()
                        result = (
                            result[:start]
                            + f"|first{suffix}={full_given}"
                            + result[end:]
                        )
                        break
        return result

    @staticmethod
    def _try_fetch_authors(api: Any, doi: str) -> list[tuple[str, str]]:
        """Fetch full author names from multiple sources, returning the best result.

        Tries CrossRef → OpenAlex → DataCite → PubMed in parallel, picks the
        one with the most complete (longest) given names.
        """
        tasks = [
            ("CrossRef", lambda d=doi: api.doi_to_authors(d)),
            ("OpenAlex", lambda d=doi: api.doi_to_authors_openalex(d)),
            ("DataCite", lambda d=doi: api.doi_to_authors_datacite(d)),
            ("PubMed", lambda d=doi: api.doi_to_authors_pubmed(d)),
        ]
        results = api.concurrent_fetch(tasks)
        best: list[tuple[str, str]] = []
        best_score = 0
        for result in results.values():
            if not result:
                continue
            score = sum(len(g) for _, g in result)
            if score > best_score:
                best = result
                best_score = score
        return best

    def process(self, text: str, context: dict[str, Any]) -> ProcessingResult:
        """Convert author styles and/or enrich abbreviated given names."""
        original = text
        changes = {"authors": False}
        style = context.get("author_style", "normal")
        refresh = context.get("refresh_authors", False)
        api = context.get("api")
        doi = context.get("doi")
        max_authors = context.get("max_authors", 6)
        skip_org_authors = context.get("skip_org_authors", False)

        if style == "normal":
            has_vauthors = bool(AuthorModule._VAUTHORS_RE.search(text))

            if has_vauthors:
                # Strip any existing last/first to avoid duplicates
                for i in range(1, 13):
                    lk = r"last\d?" if i == 1 else f"last{i}"
                    fk = r"first\d?" if i == 1 else f"first{i}"
                    text = re.sub(r"\|\s*" + lk + r"\s*=[^\|}]+", "", text)
                    text = re.sub(r"\|\s*" + fk + r"\s*=[^\|}]+", "", text)
                text = re.sub(r"\|\s*\|", "|", text).strip()
                # Vancouver → normal
                full_names = None
                if refresh and api and doi:
                    full_names = self._try_fetch_authors(api, doi)

                new_text = self._vauthors_to_lastfirst(
                    text, full_names=full_names, max_authors=max_authors
                )
                if new_text != text:
                    text = new_text
                    changes["authors"] = True
            else:
                # Already normal → enrich abbreviated first names
                if refresh and api and doi:
                    full_names = self._try_fetch_authors(api, doi)
                    if full_names:
                        new_text = self._enrich_lastfirst(
                            text, full_names, max_authors=max_authors
                        )
                        if new_text != text:
                            text = new_text
                            changes["authors"] = True
        elif style == "vancouver":
            # Normal → Vancouver
            if AuthorModule._VAUTHORS_RE.search(text):
                # Already has vauthors — strip redundant last/first fields
                for i in range(1, 13):
                    lk = r"last\d?" if i == 1 else f"last{i}"
                    fk = r"first\d?" if i == 1 else f"first{i}"
                    text = re.sub(r"\|\s*" + lk + r"\s*=[^\|}]+", "", text)
                    text = re.sub(r"\|\s*" + fk + r"\s*=[^\|}]+", "", text)
                text = re.sub(r"\|\s*\|", "|", text).strip()
            else:
                new_text = self._lastfirst_to_vauthors(
                    text,
                    max_authors=max_authors,
                    skip_org_authors=skip_org_authors,
                )
                if new_text != text:
                    text = new_text
            if text != original:
                changes["authors"] = True

        # --- Diagnostic-only checks (flag without modifying) ---

        # 1. Multiple names in a single field
        if not changes.get("multi-name-field"):
            for m in re.finditer(_param_re(r"(?:last|first)\d*"), text):
                val = m.group(1).strip()
                if _MULTI_NAME_SEP.search(val):
                    changes["multi-name-field"] = True
                    break

        # 2. Numeric author names
        if not changes.get("numeric-name"):
            for m in re.finditer(_param_re(r"last\d*"), text):
                val = m.group(1).strip()
                if val.isdigit():
                    changes["numeric-name"] = True
                    break

        # 3. Generic/placeholder author names
        if not changes.get("generic-name"):
            for m in re.finditer(_param_re(r"(?:last|first)\d*"), text):
                val = m.group(1).strip().lower()
                if val in _GENERIC_NAMES:
                    changes["generic-name"] = True
                    break

        # 4. |others= duplicating author names
        if not changes.get("others-duplicate"):
            others_m = re.search(_param_re("others"), text)
            if others_m:
                others_val = others_m.group(1).lower()
                # Collect all author/editor/translator names from the template
                seen = set()
                for m in re.finditer(
                    _param_re(r"(?:last|first|author|editor|translator)\d*"), text
                ):
                    name = m.group(1).strip().lower()
                    if name:
                        seen.add(name)
                if seen and any(n in others_val for n in seen if len(n) > 2):
                    changes["others-duplicate"] = True

        return ProcessingResult(text=text, changes=changes)
