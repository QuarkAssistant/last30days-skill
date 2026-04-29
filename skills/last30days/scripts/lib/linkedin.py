"""LinkedIn retrieval via the configured web-search backend.

LinkedIn does not expose a broadly usable public search API.  This module
therefore treats LinkedIn as a scoped web-search source: it queries the same
Brave/Exa/Serper/Parallel backends used by the generic web source, but forces
results to linkedin.com and normalizes them as a first-class ``linkedin``
source for scoring/rendering.
"""

from __future__ import annotations

import urllib.parse
from urllib.parse import urlparse

from . import dates, grounding, http


LINKEDIN_SITE_FILTER = "(site:linkedin.com/posts OR site:linkedin.com/pulse OR site:linkedin.com/in OR site:linkedin.com/company)"


def search_linkedin(
    query: str,
    date_range: tuple[str, str],
    config: dict,
    backend: str = "auto",
    count: int = 8,
) -> tuple[list[dict], dict]:
    """Search LinkedIn pages/posts through the configured web backend.

    Backends are asked to enforce freshness where they support it.  If a result
    has no explicit date but came from a freshness-filtered backend response, we
    keep it with low date confidence rather than dropping the only LinkedIn
    signal; LinkedIn often hides post dates from search snippets.
    """
    backend = _resolve_backend(config, backend)
    if not backend:
        return [], {}

    scoped_query = _linkedin_query(query)
    if backend == "brave":
        items = _brave(scoped_query, date_range, config["BRAVE_API_KEY"], count)
    elif backend == "exa":
        items = _exa(scoped_query, date_range, config["EXA_API_KEY"], count)
    elif backend == "serper":
        items = _serper(scoped_query, date_range, config["SERPER_API_KEY"], count)
    elif backend == "parallel":
        items = _parallel(scoped_query, date_range, config["PARALLEL_API_KEY"], count)
    else:
        raise ValueError(f"Unsupported LinkedIn backend: {backend!r}")

    artifact = {
        "label": "linkedin",
        "backend": backend,
        "webSearchQueries": [scoped_query],
        "resultCount": len(items),
    }
    return items, artifact


def _resolve_backend(config: dict, backend: str) -> str | None:
    if backend == "none":
        return None
    if backend == "auto":
        if config.get("BRAVE_API_KEY"):
            return "brave"
        if config.get("EXA_API_KEY"):
            return "exa"
        if config.get("SERPER_API_KEY"):
            return "serper"
        if config.get("PARALLEL_API_KEY"):
            return "parallel"
        return None
    key_map = {
        "brave": "BRAVE_API_KEY",
        "exa": "EXA_API_KEY",
        "serper": "SERPER_API_KEY",
        "parallel": "PARALLEL_API_KEY",
    }
    required = key_map.get(backend)
    if not required:
        raise ValueError(f"Unsupported LinkedIn backend: {backend!r}")
    if not config.get(required):
        raise RuntimeError(f"{required} is required when web_backend={backend!r}")
    return backend


def _linkedin_query(query: str) -> str:
    cleaned = " ".join(str(query or "").split())
    if "site:linkedin.com" in cleaned.lower():
        return cleaned
    return f"{cleaned} {LINKEDIN_SITE_FILTER}".strip()


def _base_item(
    *,
    prefix: str,
    index: int,
    title: str,
    url: str,
    snippet: str,
    date: str | None,
    backend: str,
) -> dict:
    return {
        "id": f"{prefix}{index + 1}",
        "title": title or _linkedin_type(url).title(),
        "url": url,
        "source_domain": _domain(url),
        "snippet": snippet,
        "date": date,
        "date_confidence": "med" if date else "low",
        "relevance": 0.76,
        "why_relevant": f"LinkedIn result via {backend}",
        "metadata": {
            "backend": backend,
            "linkedin_type": _linkedin_type(url),
            "freshness_filter": date_range_label(date),
        },
    }


def _brave(query: str, date_range: tuple[str, str], api_key: str, count: int) -> list[dict]:
    url = (
        "https://api.search.brave.com/res/v1/web/search?"
        + urllib.parse.urlencode({"q": query, "count": count, "freshness": f"{date_range[0]}to{date_range[1]}"})
    )
    data = http.request("GET", url, headers={"X-Subscription-Token": api_key}, timeout=15)
    items = []
    for i, result in enumerate((data.get("web", {}).get("results", []) or [])[:count]):
        url_value = result.get("url", "")
        if not _is_linkedin_url(url_value):
            continue
        raw_date = result.get("page_age") or ""
        pub_date = _normalize_date(raw_date[:10]) if raw_date else None
        if pub_date and not _in_date_range(pub_date, date_range):
            continue
        items.append(_base_item(
            prefix="LI",
            index=i,
            title=result.get("title", ""),
            url=url_value,
            snippet=result.get("description", ""),
            date=pub_date,
            backend="Brave",
        ))
    return items


def _exa(query: str, date_range: tuple[str, str], api_key: str, count: int) -> list[dict]:
    items = _exa_request(query, date_range, api_key, count)

    # Person/company profile pages are often evergreen and Exa may omit them
    # when a published-date window is applied. Run a small profile-only pass
    # without the freshness filter so identity lookups such as "Amanda Dong
    # Google" can still anchor on the right LinkedIn profile, while posts and
    # pulse articles remain date-bounded above.
    profile_query = _profile_query(query)
    if profile_query:
        items = _dedupe_items(
            _exa_request(profile_query, None, api_key, min(count, 4)) + items
        )[:count]
    return items


def _exa_request(
    query: str,
    date_range: tuple[str, str] | None,
    api_key: str,
    count: int,
) -> list[dict]:
    payload = {
        "query": query,
        "type": "auto",
        "numResults": count,
        "includeDomains": ["linkedin.com"],
        "contents": {"text": {"maxCharacters": 2000}},
    }
    if date_range:
        payload["startPublishedDate"] = f"{date_range[0]}T00:00:00.000Z"
        payload["endPublishedDate"] = f"{date_range[1]}T23:59:59.999Z"

    data = http.request(
        "POST", "https://api.exa.ai/search",
        headers={"x-api-key": api_key},
        json_data=payload,
        timeout=15,
    )
    items = []
    for i, result in enumerate((data.get("results", []) or [])[:count]):
        if not isinstance(result, dict):
            continue
        url_value = result.get("url", "")
        if not _is_linkedin_url(url_value):
            continue
        raw_date = result.get("publishedDate") or ""
        pub_date = _normalize_date(raw_date.split("T")[0] if "T" in raw_date else raw_date[:10]) if raw_date else None
        if pub_date and not _in_date_range(pub_date, date_range):
            continue
        items.append(_base_item(
            prefix="LI",
            index=i,
            title=result.get("title", ""),
            url=url_value,
            snippet=(result.get("text") or "")[:500],
            date=pub_date,
            backend="Exa",
        ))
    return items


def _profile_query(query: str) -> str:
    cleaned = " ".join(str(query or "").split())
    lower = cleaned.lower()
    if "site:linkedin.com" in lower and "site:linkedin.com/in" not in lower:
        return ""
    base = cleaned.replace(LINKEDIN_SITE_FILTER, "").strip()
    if not base:
        return ""
    if "site:linkedin.com/in" in lower and LINKEDIN_SITE_FILTER not in cleaned:
        return cleaned
    return f"{base} site:linkedin.com/in"


def _dedupe_items(items: list[dict]) -> list[dict]:
    seen: set[str] = set()
    deduped: list[dict] = []
    for item in items:
        key = _canonical_url(item.get("url", ""))
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def _canonical_url(url: str) -> str:
    parsed = urlparse(str(url or ""))
    if not parsed.netloc:
        return ""
    path = parsed.path.rstrip("/").lower()
    return f"{parsed.netloc.lower()}{path}"


def _serper(query: str, date_range: tuple[str, str], api_key: str, count: int) -> list[dict]:
    data = http.request(
        "POST", "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key},
        json_data={
            "q": query,
            "num": count,
            "tbs": f"cdr:1,cd_min:{grounding._serper_date_param(date_range[0])},cd_max:{grounding._serper_date_param(date_range[1])}",
        },
        timeout=15,
    )
    items = []
    for i, result in enumerate((data.get("organic", []) or [])[:count]):
        url_value = result.get("link", "")
        if not _is_linkedin_url(url_value):
            continue
        pub_date = grounding._parse_serper_date(result.get("date") or "")
        if pub_date and not _in_date_range(pub_date, date_range):
            continue
        items.append(_base_item(
            prefix="LI",
            index=i,
            title=result.get("title", ""),
            url=url_value,
            snippet=result.get("snippet", ""),
            date=pub_date,
            backend="Serper",
        ))
    return items


def _parallel(query: str, date_range: tuple[str, str], api_key: str, count: int) -> list[dict]:
    dated_query = f"{query} after:{date_range[0]} before:{date_range[1]}"
    data = http.request(
        "POST", "https://api.parallel.ai/v1/search",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json_data={"query": dated_query, "max_results": count},
        timeout=15,
    )
    items = []
    for i, result in enumerate((data.get("results", []) or [])[:count]):
        if not isinstance(result, dict):
            continue
        url_value = result.get("url", "")
        if not _is_linkedin_url(url_value):
            continue
        raw_date = result.get("published_date") or ""
        pub_date = _normalize_date(raw_date[:10]) if raw_date else None
        if pub_date and not _in_date_range(pub_date, date_range):
            continue
        items.append(_base_item(
            prefix="LI",
            index=i,
            title=result.get("title", ""),
            url=url_value,
            snippet=result.get("snippet", ""),
            date=pub_date,
            backend="Parallel",
        ))
    return items


def _normalize_date(value: object) -> str | None:
    parsed = dates.parse_date(str(value).strip()) if value else None
    return parsed.date().isoformat() if parsed else None


def _in_date_range(pub_date: str | None, date_range: tuple[str, str]) -> bool:
    return bool(pub_date and date_range[0] <= pub_date <= date_range[1])


def _domain(url: str) -> str:
    return urlparse(url).netloc.strip().lower()


def _is_linkedin_url(url: str) -> bool:
    domain = _domain(url)
    return domain == "linkedin.com" or domain.endswith(".linkedin.com")


def _linkedin_type(url: str) -> str:
    path = urlparse(url).path.lower()
    if "/posts/" in path or "/feed/update" in path:
        return "post"
    if "/pulse/" in path:
        return "article"
    if "/in/" in path:
        return "profile"
    if "/company/" in path:
        return "company"
    return "result"


def date_range_label(date: str | None) -> str:
    return "backend_date" if date else "backend_freshness_no_result_date"
