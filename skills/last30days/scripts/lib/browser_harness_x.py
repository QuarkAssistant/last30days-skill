"""X search fallback via browser-harness and the logged-in Chrome session.

Use this only when API/CLI X backends fail. It drives x.com/search through
browser-harness (CDP attached to the user's Chrome) and extracts visible posts
from rendered article cards.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .relevance import token_overlap_relevance as _compute_relevance


DEPTH_CONFIG = {
    "quick": 6,
    "default": 12,
    "deep": 20,
}


def _log(message: str) -> None:
    sys.stderr.write(f"[browser-harness-x] {message}\n")
    sys.stderr.flush()


def is_available() -> bool:
    return shutil.which("browser-harness") is not None


def search_x(
    query: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    relevance_query: str | None = None,
) -> dict[str, Any]:
    """Search X through browser-harness.

    Returns a dict with ``items`` or ``error``. The output is intentionally
    shaped like the other X backends so ``parse_x_response`` can normalize it.
    """
    if not is_available():
        return {"error": "browser-harness not found in PATH", "items": []}

    count = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    search_query = f"{query} since:{from_date} until:{to_date}".strip()
    url = "https://x.com/search?q=" + quote(search_query) + "&src=typed_query&f=live"

    script = _browser_script(url, count)
    script_path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as handle:
            handle.write(script)
            script_path = Path(handle.name)
        result = subprocess.run(
            ["browser-harness", "-c", f"exec(open({str(script_path)!r}).read())"],
            capture_output=True,
            text=True,
            timeout=75,
        )
        if result.returncode != 0:
            return {"error": (result.stderr or result.stdout or "browser-harness failed").strip(), "items": []}
        payload = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        return {"error": "browser-harness X search timed out", "items": []}
    except json.JSONDecodeError as exc:
        return {"error": f"Invalid JSON from browser-harness: {exc}", "items": []}
    except Exception as exc:  # pragma: no cover - defensive boundary
        return {"error": f"{type(exc).__name__}: {exc}", "items": []}
    finally:
        if script_path:
            try:
                script_path.unlink()
            except OSError:
                pass

    relevance_query = relevance_query or query
    items = []
    for item in payload.get("items") or []:
        parsed = _parse_item(item, query=relevance_query, from_date=from_date, to_date=to_date)
        if parsed:
            items.append(parsed)
        if len(items) >= count:
            break
    return {"items": items, "url": url, "info": payload.get("info")}


def parse_x_response(response: dict[str, Any], topic: str = "") -> list[dict[str, Any]]:
    if response.get("error"):
        _log(f"Error in response: {response['error']}")
        return []
    return list(response.get("items") or [])


def _browser_script(url: str, count: int) -> str:
    return f"""
import json
ensure_real_tab()
goto_url({url!r})
wait_for_load(25)
wait(4)
try:
    info = page_info()
except Exception as exc:
    info = {{'page_info_error': repr(exc)}}
items = js('''
const articles = [...document.querySelectorAll('article')].slice(0, {max(count * 2, 10)});
return articles.map((article, index) => {{
  const links = [...article.querySelectorAll('a[href]')].map(a => a.href).filter(Boolean);
  const status = links.find(h => /\\/status\\/\\d+/.test(h)) || '';
  const timeEl = article.querySelector('time');
  return {{
    index,
    text: article.innerText || '',
    url: status,
    links: links.slice(0, 12),
    datetime: timeEl ? (timeEl.getAttribute('datetime') || '') : ''
  }};
}});
''') or []
print(json.dumps({{'info': info, 'items': items}}, ensure_ascii=False))
"""


def _parse_item(raw: dict[str, Any], query: str, from_date: str, to_date: str) -> dict[str, Any] | None:
    url = str(raw.get("url") or "")
    text = _clean_article_text(str(raw.get("text") or ""))
    if not url or not text:
        return None
    tweet_id = _tweet_id(url)
    if not tweet_id:
        return None
    date = _date_from_datetime(str(raw.get("datetime") or ""))
    if date and not (from_date <= date <= to_date):
        return None
    author = _author_from_url(url)
    relevance = _compute_relevance(query, text) if query else 0.5
    if relevance < 0.30:
        return None
    return {
        "id": f"BHX{tweet_id}",
        "text": text[:500],
        "url": url,
        "author_handle": author,
        "date": date,
        "engagement": None,
        "why_relevant": "Rendered X search result via browser-harness fallback",
        "relevance": relevance,
    }


def _clean_article_text(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    drop = {
        "promoted",
        "show this thread",
        "translate post",
        "view post engagements",
    }
    cleaned = [line for line in lines if line.lower() not in drop]
    return "\n".join(cleaned)


def _tweet_id(url: str) -> str:
    match = re.search(r"/status/(\d+)", url)
    return match.group(1) if match else ""


def _author_from_url(url: str) -> str:
    match = re.search(r"x\.com/([^/]+)/status/\d+", url)
    return match.group(1) if match else ""


def _date_from_datetime(value: str) -> str | None:
    match = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    return match.group(1) if match else None
