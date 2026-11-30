"""Lightweight HTTP-first webpage text extractor and DuckDuckGo snippet searcher."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

import httpx
from bs4 import BeautifulSoup

if TYPE_CHECKING:
    from vayu.tools.browser_controller import BrowserController

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}
_NOISE_TAGS = ("script", "style", "noscript", "svg", "nav", "footer", "aside", "header", "form", "iframe")
_JS_WALL_HINTS = (
    "enable javascript",
    "javascript is disabled",
    "just a moment",
    "checking your browser",
    "cf-browser-verification",
)


def _normalize_http_url(url: str) -> str:
    raw = url.strip()
    if not raw:
        raise ValueError("URL cannot be empty.")
    parsed = urlparse(raw)
    if parsed.scheme:
        if parsed.scheme.lower() not in ("http", "https"):
            raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")
        return raw
    return f"https://{raw}"


def extract_readable_text(html: str, max_chars: int = 8000) -> tuple[str, str]:
    """Extract `(title, readable_text)` from HTML while stripping scripts/nav/footer clutter."""
    if not html:
        return "", ""

    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""

    for tag_name in _NOISE_TAGS:
        for node in soup.find_all(tag_name):
            node.decompose()

    target = None
    for selector in ("article", "main"):
        candidates = soup.find_all(selector)
        if candidates:
            best = max(candidates, key=lambda el: len(el.get_text(" ", strip=True)))
            if len(best.get_text(" ", strip=True)) >= 40:
                target = best
                break

    if target is None:
        target = soup.body or soup

    lines = [
        " ".join(line.split())
        for line in target.get_text("\n").splitlines()
    ]
    cleaned = "\n".join(line for line in lines if line)

    limit = max(1, int(max_chars))
    if len(cleaned) > limit:
        cleaned = cleaned[:limit] + "\n...[truncated]"

    return title, cleaned


def fetch_webpage_text(
    url: str,
    max_chars: int = 8000,
    *,
    controller: BrowserController | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch and extract readable webpage text via `httpx`, falling back to Playwright only if needed."""
    try:
        normalized_url = _normalize_http_url(url)
    except ValueError as exc:
        return {"success": False, "error": str(exc)}

    try:
        if client is not None:
            resp = client.get(normalized_url, headers=_DEFAULT_HEADERS, follow_redirects=True, timeout=8.0)
        else:
            with httpx.Client(headers=_DEFAULT_HEADERS, follow_redirects=True, timeout=8.0) as http_client:
                resp = http_client.get(normalized_url)

        title, content = extract_readable_text(resp.text, max_chars=max_chars)
        lowered_body = resp.text.lower()
        looks_js_walled = (
            resp.status_code in (401, 403, 429, 503)
            or (len(content) < 120 and any(hint in lowered_body for hint in _JS_WALL_HINTS))
        )

        if not looks_js_walled and resp.status_code < 400 and content:
            return {
                "success": True,
                "url": str(resp.url),
                "title": title,
                "content": content,
                "source": "httpx",
            }

        if controller is not None:
            return controller.fetch_page_text(normalized_url, max_chars=max_chars)

        if resp.status_code >= 400:
            return {
                "success": False,
                "url": str(resp.url),
                "error": f"HTTP {resp.status_code} fetching {normalized_url}",
            }

        return {
            "success": True,
            "url": str(resp.url),
            "title": title,
            "content": content,
            "source": "httpx",
        }
    except Exception as exc:
        if controller is not None:
            try:
                return controller.fetch_page_text(normalized_url, max_chars=max_chars)
            except Exception as pw_exc:
                return {"success": False, "url": normalized_url, "error": f"{exc}; Playwright fallback failed: {pw_exc}"}
        return {"success": False, "url": normalized_url, "error": str(exc)}


def _unwrap_ddg_url(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = f"https:{href}"
    parsed = urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg:
            return uddg[0]
    return href


def web_search_snippets(
    query: str,
    max_results: int = 5,
    *,
    client: httpx.Client | None = None,
) -> list[dict[str, str]]:
    """Search DuckDuckGo HTML lightweight endpoint and return structured result snippets."""
    cleaned_query = query.strip()
    if not cleaned_query:
        return []

    limit = max(1, min(int(max_results), 15))
    search_url = "https://html.duckduckgo.com/html/"

    try:
        if client is not None:
            resp = client.get(
                search_url,
                params={"q": cleaned_query},
                headers=_DEFAULT_HEADERS,
                follow_redirects=True,
                timeout=8.0,
            )
        else:
            with httpx.Client(headers=_DEFAULT_HEADERS, follow_redirects=True, timeout=8.0) as http_client:
                resp = http_client.get(search_url, params={"q": cleaned_query})
        resp.raise_for_status()
    except Exception:
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    results: list[dict[str, str]] = []
    for block in soup.select(".result, .results_links"):
        link = block.select_one("a.result__a")
        if link is None:
            continue
        title = " ".join(link.get_text(" ", strip=True).split())
        href = _unwrap_ddg_url(str(link.get("href") or ""))
        snippet_el = block.select_one(".result__snippet")
        snippet = " ".join(snippet_el.get_text(" ", strip=True).split()) if snippet_el else ""
        if title and href:
            results.append({"title": title, "url": href, "snippet": snippet})
        if len(results) >= limit:
            break

    return results
