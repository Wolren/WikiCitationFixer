"""
Shortened footnote (SFN) converter module.

Converts inline ``<ref>{{cite ...}}</ref>{{rp|p=X}}`` patterns into
``{{sfn|Surname|Year|p=X}}`` templates and collects the full citations in a
``== Sources ==`` section.

Behavior parity with the TS ``src/lib/sfn.ts`` converter:
    - rp template family: ``{{rp}}``, ``{{Reference page}}``, ``{{Rp}}``,
      ``{{RP}}``, ``{{sup}}``, and ``:42`` colon markers
    - page params: p/page/pp/pages/loc/at plus bare numbers
    - self-closing ref reuses become sfn (with their own rp pages when present)
    - existing ``{{sfn}}`` templates are never duplicated
    - verbatim regions (comments, ``<nowiki>``) are never touched
    - pageConflict: "rp" (default, rp pages win), "both" (merge), "cite" (cite wins)
    - Sources section dedup by exact citation text; merges into existing
      Sources / Works cited / Bibliography sections

Deliberate robustness improvements over the TS port:
    - forward references: a reuse of a named ref that appears BEFORE its
      definition is still converted once the definition is consumed
    - a citation without a year is never converted (an sfns without a year
      cannot resolve against Sources)
    - reuse conversion (post-pass) is verbatim-region aware
"""

import re

# --- Verbatim regions (comments / nowiki) ---

_VERBATIM_OPEN = re.compile(r"<!--|<nowiki>", re.IGNORECASE)
_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_NOWIKI_RE = re.compile(r"<nowiki>[\s\S]*?</nowiki>", re.IGNORECASE)


def _skip_verbatim(text: str, pos: int) -> int:
    """Advance past a verbatim region starting at *pos*, if any."""
    rest = text[pos:]
    m = _COMMENT_RE.match(rest)
    if m:
        return pos + m.end()
    m = _NOWIKI_RE.match(rest)
    if m:
        return pos + m.end()
    return pos


def _match_bracketed(text: str, start: int) -> int:
    """Return the index just past the ``}}`` matching ``{{`` at *start*.

    Returns -1 when the template is unbalanced.
    """
    depth = 0
    i = start
    while i < len(text) - 1:
        ch, nxt = text[i], text[i + 1]
        if ch == "{" and nxt == "{":
            depth += 1
            i += 2
        elif ch == "}" and nxt == "}":
            depth -= 1
            i += 2
            if depth <= 0:
                return i if depth == 0 else -1
        else:
            i += 1
    return -1


# --- rp page markers ---

_RP_OPEN_RE = re.compile(
    r"\{\{\s*(?:rp|reference\s*page|sup)\s*\|", re.IGNORECASE
)
_SUP_RE = re.compile(r"<sup[^>]*>([^<]*)</sup>", re.IGNORECASE)
_COLON_RE = re.compile(r":\s*(\d[\d\-\u2013,]*)")

_PAGE_PARAM_KEYS = ("p", "page", "pp", "pages", "loc", "at")


def _parse_rp_params(rp_body: str) -> dict[str, str]:
    """Parse an rp template body into page params.

    ``p=15`` → ``{"p": "15"}``; bare ``23`` → ``{"page": "23"}``.
    """
    params: dict[str, str] = {}
    inner = re.sub(
        r"^\{\{\s*(?:rp|reference\s*page|sup)\s*\|?", "", rp_body, flags=re.I
    )
    inner = re.sub(r"\s*\}\}\s*$", "", inner)
    for item in inner.split("|"):
        item = item.strip()
        if not item:
            continue
        m = re.match(r"^\s*(page|p|pages|pp|loc|at)\s*=\s*(.+?)\s*$", item, re.I)
        if m:
            key = m.group(1).lower()
            val = m.group(2).strip()
            if key in ("p", "page"):
                params["page"] = val
            elif key in ("pages", "pp"):
                params["pages"] = val
            elif key == "loc":
                params["loc"] = val
            elif key == "at":
                params["at"] = val
        else:
            stripped = re.sub(r"^:", "", item)
            bare = re.match(r"^\s*(\d[\d\-\u2013,]*)\s*$", stripped)
            if bare:
                params["page"] = bare.group(1)
    return params


def _parse_html_sup(content: str) -> dict[str, str]:
    """Parse a ``<sup>23</sup>`` page marker."""
    stripped = re.sub(r"^:", "", content)
    bare = re.match(r"^\s*(\d[\d\-\u2013,]*)\s*$", stripped)
    if bare:
        val = bare.group(1)
        if re.search(r"[\u2013\-,]", val):
            return {"pages": val}
        return {"page": val}
    return {}


def _extract_rp_chain(text: str, start: int) -> list[tuple[dict[str, str], int]]:
    """Collect consecutive rp/sup/colon page markers after *start*.

    Returns a list of ``(params, end)`` in document order.
    """
    results: list[tuple[dict[str, str], int]] = []
    pos = start
    while pos < len(text) - 1:
        while pos < len(text) and text[pos].isspace():
            pos += 1
        rest = text[pos:]
        m = _RP_OPEN_RE.match(rest)
        if m:
            rp_start = pos
            rp_end = _match_bracketed(text, rp_start)
            if rp_end == -1:
                break
            params = _parse_rp_params(text[rp_start:rp_end])
            if not params:
                break
            results.append((params, rp_end))
            pos = rp_end
            continue
        m = _SUP_RE.match(rest)
        if m:
            params = _parse_html_sup(m.group(1).strip())
            if params:
                results.append((params, pos + m.end()))
                pos += m.end()
                continue
        m = _COLON_RE.match(rest)
        if m:
            val = m.group(1)
            params = {"pages": val} if re.search(r"[\u2013\-,]", val) else {"page": val}
            results.append((params, pos + m.end()))
            pos += m.end()
            continue
        break
    return results


# --- cite template parsing ---

def _parse_cite_params(cite: str) -> dict[str, str]:
    """Parse ``|name=value`` params from a cite template, bracket-aware.

    Nested ``{{templates}}`` and ``[[links]]`` inside values are respected.
    """
    params: dict[str, str] = {}
    if not cite.startswith("{{"):
        return params
    i = 2
    n = len(cite)

    def skip_ws(idx: int) -> int:
        while idx < n and cite[idx].isspace():
            idx += 1
        return idx

    def skip_word(idx: int) -> int:
        while idx < n and (cite[idx].isalnum() or cite[idx] in "_-"):
            idx += 1
        return idx

    i = skip_ws(i)
    i = skip_word(i)  # template name
    i = skip_ws(i)
    i = skip_word(i)  # second word (cite journal)
    i = skip_ws(i)

    while i < n:
        i = skip_ws(i)
        if i >= n or cite[i] != "|":
            break
        i += 1
        i = skip_ws(i)
        name_start = i
        while i < n and (cite[i].isalnum() or cite[i] in "_-"):
            i += 1
        if i == name_start:
            continue
        name = cite[name_start:i]
        i = skip_ws(i)
        if i >= n or cite[i] != "=":
            continue
        i += 1
        i = skip_ws(i)
        value = ""
        while i < n:
            ch = cite[i]
            nxt = cite[i + 1] if i + 1 < n else ""
            if ch == "{" and nxt == "{":
                end = _match_bracketed(cite, i)
                if end == -1:
                    break
                value += cite[i:end]
                i = end
            elif ch == "[" and nxt == "[":
                j = i + 2
                while j < n - 1 and not (cite[j] == "]" and cite[j + 1] == "]"):
                    j += 1
                if j >= n - 1:
                    value += cite[i:]
                    i = n
                    break
                value += cite[i : j + 2]
                i = j + 2
            elif ch in "|}":
                break
            else:
                value += ch
                i += 1
        params[name.lower()] = value.strip()
    return params


def _extract_ref_name(ref_tag: str) -> str | None:
    """Extract the name attribute from a ref tag (quoted or unquoted)."""
    m = re.search(r"\s+name\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", ref_tag, re.I)
    return m.group(1) or m.group(2) if m else None


def _sanitize_title(title: str) -> str:
    return title.replace("|", "-").strip()


def _get_author_surnames(params: dict[str, str]) -> list[str]:
    """Collect surnames (last/last1-4, author, vauthors, title fallback)."""
    last1 = params.get("last") or params.get("last1") or ""
    if last1:
        surnames = [last1.strip()]
        for i in range(2, 5):
            n = params.get(f"last{i}")
            if n:
                surnames.append(n.strip())
        return surnames
    if params.get("author"):
        return [params["author"].strip()]
    if params.get("vauthors"):
        return [params["vauthors"].strip()]
    if params.get("title"):
        return [_sanitize_title(params["title"])]
    return []


def _extract_year_from_date(date: str) -> str:
    if not date:
        return ""
    m = re.search(r"\b(\d{4})\b", date)
    return m.group(1) if m else ""


def _get_year(params: dict[str, str]) -> str:
    """Year from |year=, |date=, or |archive-date=."""
    return (
        params.get("year")
        or _extract_year_from_date(params.get("date", ""))
        or _extract_year_from_date(params.get("archive-date", ""))
        or ""
    )


def _build_sfn_body(
    surnames: list[str], year: str, params: dict[str, str]
) -> str:
    """Build the sfn body: Surnames|Year|loc=|p=|pp=|at= (TS order)."""
    parts = [s.strip() for s in surnames if s.strip()]
    if year:
        parts.append(year)
    if params.get("loc"):
        parts.append(f"loc={params['loc']}")
    if params.get("page"):
        parts.append(f"p={params['page']}")
    if params.get("pages"):
        parts.append(f"pp={params['pages']}")
    if params.get("at"):
        parts.append(f"at={params['at']}")
    return "|".join(parts)


def _strip_page_params(sfn_body: str) -> str:
    """Remove p/page/pp/pages/loc/at params from an sfn body."""
    kept = []
    for part in sfn_body.split("|"):
        key = part.split("=")[0].strip().lower()
        if key not in _PAGE_PARAM_KEYS:
            kept.append(part)
    return "|".join(kept)


def _add_page_params(parts: list[str], params: dict[str, str]) -> None:
    if params.get("loc"):
        parts.append(f"loc={params['loc']}")
    if params.get("page"):
        parts.append(f"p={params['page']}")
    if params.get("pages"):
        parts.append(f"pp={params['pages']}")
    if params.get("at"):
        parts.append(f"at={params['at']}")


def _normalize_sfn_body(body: str) -> str:
    """Normalize an sfn body for dedup comparison (strip ref=, unify spacing)."""
    body = re.sub(r"\bref\s*=\s*[^|}]+", "", body, flags=re.I)
    body = re.sub(r"\s*\|\s*", "|", body)
    body = re.sub(r"\s*=\s*", "=", body)
    return body.strip()


# --- Sources section ---

_SOURCES_HEADINGS = re.compile(
    r"^==\s*(?:Sources|Works?\s?[Cc]ited|Bibliography)\s*==\s*$", re.MULTILINE
)
_REFLIST_HEADINGS = re.compile(
    r"^==\s*(?:References|Notes|Footnotes|Further reading)\s*==\s*$",
    re.MULTILINE | re.IGNORECASE,
)


def _insert_sources_section(text: str, sources: list[str]) -> str:
    """Merge *sources* (``* {{cite ...}}`` bullets) into the text."""
    if not sources:
        return text

    existing = _SOURCES_HEADINGS.search(text)
    if existing:
        heading_end = existing.end()
        after = text[heading_end:]
        next_section = re.search(r"^==\s", after, re.MULTILINE)
        section_end = heading_end + next_section.start() if next_section else len(text)
        existing_content = text[heading_end:section_end]
        existing_set = {
            line.strip().lstrip("* ").strip()
            for line in existing_content.split("\n")
            if line.strip().startswith("* ")
        }
        to_add = [
            s for s in sources if s.lstrip("* ").strip() not in existing_set
        ]
        if not to_add:
            return text
        return (
            text[:section_end]
            + "\n"
            + "\n".join(to_add)
            + "\n"
            + text[section_end:]
        )

    reflist = _REFLIST_HEADINGS.search(text)
    if reflist:
        heading_end = reflist.end()
        rest = text[heading_end:]
        next_h = re.search(r"^==\s", rest, re.MULTILINE)
        section_end = heading_end + next_h.start() if next_h else len(text)
        before, after = text[:section_end], text[section_end:]
        return before + "\n\n== Sources ==\n" + "\n".join(sources) + "\n" + after

    return text + "\n\n== Sources ==\n" + "\n".join(sources) + "\n"


# --- Main converter ---

def convert_to_sfn(text: str, page_conflict: str = "rp") -> str:
    """Convert inline cite refs with rp markers into ``{{sfn}}`` templates.

    Args:
        text: Full wikitext.
        page_conflict: "rp" (default — rp pages win), "both" (merge),
            "cite" (cite's internal pages win).
    """
    sources: list[str] = []
    sources_set: set[str] = set()
    ref_bodies: dict[str, str] = {}
    out: list[str] = []
    generated_sfn_bodies: set[str] = set()
    existing_sfn_bodies: set[str] = set()
    consumed_refs: set[str] = set()

    def emit_sfn(sfn_body: str) -> None:
        key = _normalize_sfn_body(sfn_body)
        if key in existing_sfn_bodies or key in generated_sfn_bodies:
            return
        generated_sfn_bodies.add(key)
        out.append(f"{{{{sfn|{sfn_body}}}}}")

    # --- Pre-scan 1: existing {{sfn}} templates ---
    ps = 0
    while ps < len(text) - 1:
        skipped = _skip_verbatim(text, ps)
        if skipped > ps:
            ps = skipped
            continue
        m = re.match(r"\{\{sfn\|", text[ps:], re.I)
        if m:
            sfn_start = ps
            sfn_end = _match_bracketed(text, sfn_start)
            if sfn_end != -1:
                inner = text[sfn_start + 6 : sfn_end - 2]
                existing_sfn_bodies.add(_normalize_sfn_body(inner))
                ps = sfn_end
                continue
        ps += 1

    # --- Pre-scan 2: named ref definitions (any position → forward refs) ---
    ps = 0
    while ps < len(text) - 1:
        skipped = _skip_verbatim(text, ps)
        if skipped > ps:
            ps = skipped
            continue
        m = re.match(r"<ref\b[^>]*>", text[ps:], re.I)
        if m and not re.search(r"/\s*>$", m.group(0)):
            name = _extract_ref_name(m.group(0))
            content_start = ps + m.end()
            cite_test = re.match(
                r"^\s*\{\{(?:cite\b|citation\b)", text[content_start:], re.I
            )
            if cite_test and name:
                cite_start = content_start + (cite_test.start() or 0)
                cite_end = _match_bracketed(text, cite_start)
                if cite_end != -1:
                    cite = text[cite_start:cite_end].strip()
                    close_ref = re.search(r"</ref\s*>", text[cite_end:], re.I)
                    if close_ref:
                        if name not in ref_bodies:
                            params = _parse_cite_params(cite)
                            surnames = _get_author_surnames(params)
                            year = _get_year(params)
                            if surnames and year:
                                ref_bodies[name] = _build_sfn_body(
                                    surnames, year, params
                                )
                        ref_end = cite_end + close_ref.end()
                        ps = ref_end
                        continue
        ps += 1

    i = 0
    n = len(text)

    while i < n:
        # ---- Skip verbatim regions ----
        skipped = _skip_verbatim(text, i)
        if skipped > i:
            out.append(text[i:skipped])
            i = skipped
            continue

        # ---- Self-closing ref: <ref name="X" /> ----
        m = re.match(r"<ref\b[^>]*/>", text[i:], re.I)
        if m:
            name = _extract_ref_name(m.group(0))
            sc_end = i + m.end()
            if name and name in ref_bodies:
                rps = _extract_rp_chain(text, sc_end)
                if rps:
                    params = rps[-1][0]
                    body = _strip_page_params(ref_bodies[name])
                    parts = [p for p in body.split("|") if p]
                    _add_page_params(parts, params)
                    emit_sfn("|".join(parts))
                    i = rps[-1][1]
                else:
                    body = _strip_page_params(ref_bodies[name])
                    if body:
                        emit_sfn(body)
                    else:
                        out.append(text[i:sc_end])
                    i = sc_end
            else:
                out.append(text[i:sc_end])
                i = sc_end
            continue

        # ---- Open ref with cite template ----
        m = re.match(r"<ref\b[^>]*>", text[i:], re.I)
        if m:
            if re.search(r"/\s*>$", m.group(0)):
                i += m.end()
                continue
            name = _extract_ref_name(m.group(0))
            content_start = i + m.end()
            cite_test = re.match(
                r"^\s*\{\{(?:cite\b|citation\b)", text[content_start:], re.I
            )
            if not cite_test:
                out.append(text[i])
                i += 1
                continue
            cite_start = content_start + (cite_test.start() or 0)
            cite_end = _match_bracketed(text, cite_start)
            if cite_end == -1:
                out.append(text[i])
                i += 1
                continue
            cite = text[cite_start:cite_end].strip()
            close_ref = re.search(r"</ref\s*>", text[cite_end:], re.I)
            if not close_ref:
                out.append(text[i])
                i += 1
                continue
            ref_end = cite_end + close_ref.end()

            rps = _extract_rp_chain(text, ref_end)
            if not rps:
                out.append(text[i:ref_end])
                i = ref_end
                continue

            params = _parse_cite_params(cite)
            last = (
                params.get("last")
                or params.get("last1")
                or params.get("author")
                or params.get("vauthors")
                or params.get("title")
                or ""
            )
            year = _get_year(params)
            if not last or not year:
                out.append(text[i:ref_end])
                i = ref_end
                continue

            rp_params = rps[-1][0]
            has_rp_page = any(rp_params.get(k) for k in _PAGE_PARAM_KEYS)
            if page_conflict == "rp" and has_rp_page:
                page_params = rp_params
            elif page_conflict == "cite":
                page_params = params
            else:  # "both"
                merged = dict(params)
                merged.update(rp_params)
                page_params = merged

            sfn_body = _build_sfn_body(_get_author_surnames(params), year, page_params)

            if cite not in sources_set:
                sources_set.add(cite)
                sources.append(f"* {cite}")
            if name:
                ref_bodies[name] = sfn_body
                consumed_refs.add(name)

            cite_ref = params.get("ref")
            ref_attr = f"|ref={cite_ref}" if cite_ref else ""
            emit_sfn(sfn_body + ref_attr)
            i = rps[-1][1]
            continue

        # ---- Existing {{sfn}} template ----
        m = re.match(r"\{\{sfn\|", text[i:], re.I)
        if m:
            sfn_start = i
            sfn_end = _match_bracketed(text, sfn_start)
            if sfn_end != -1:
                sfn_inner = text[sfn_start + 6 : sfn_end - 2]
                if _normalize_sfn_body(sfn_inner) in generated_sfn_bodies:
                    i = sfn_end
                    continue
                rps = _extract_rp_chain(text, sfn_end)
                if rps:
                    last_rp = rps[-1][0]
                    kept = _strip_page_params(sfn_inner).split("|")
                    kept = [p for p in kept if p]
                    _add_page_params(kept, last_rp)
                    emit_sfn("|".join(kept))
                    i = rps[-1][1]
                    continue
                out.append(text[i:sfn_end])
                i = sfn_end
                continue

        out.append(text[i])
        i += 1

    result = "".join(out)

    # ---- Post-pass: forward reuses of consumed refs (verbatim-aware) ----
    if consumed_refs:
        reuse_re = re.compile(
            r"<ref\s+name\s*=\s*\"([^\"]*)\"\s*/>|<ref\s+name\s*=\s*([^\s\">/]+)\s*/>",
            re.IGNORECASE,
        )
        replacements: list[tuple[int, int, str]] = []
        pos = 0
        while pos < len(result) - 1:
            skipped = _skip_verbatim(result, pos)
            if skipped > pos:
                pos = skipped
                continue
            m = reuse_re.match(result[pos:])
            if m:
                name = m.group(1) or m.group(2)
                if name and name in consumed_refs:
                    body = _strip_page_params(ref_bodies.get(name, ""))
                    if body:
                        key = _normalize_sfn_body(body)
                        if (
                            key not in existing_sfn_bodies
                            and key not in generated_sfn_bodies
                        ):
                            generated_sfn_bodies.add(key)
                            replacements.append(
                                (pos, pos + m.end(), f"{{{{sfn|{body}}}}}")
                            )
                pos += m.end()
                continue
            pos += 1
        for start, end, repl in reversed(replacements):
            result = result[:start] + repl + result[end:]

    return _insert_sources_section(result, sources)
