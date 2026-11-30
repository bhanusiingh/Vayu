"""Browser and web-search tools for Vayu."""

from __future__ import annotations

import webbrowser
from urllib.parse import quote_plus, urlparse

WEBSITE_SHORTHANDS: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "whatsapp": "https://web.whatsapp.com",
    "chatgpt": "https://chatgpt.com",
    "stackoverflow": "https://stackoverflow.com",
    "reddit": "https://www.reddit.com",
    "linkedin": "https://www.linkedin.com",
    "x": "https://x.com",
    "twitter": "https://x.com",
}

SEARCH_ENGINE_URLS: dict[str, str] = {
    "google": "https://www.google.com/search?q={query}",
    "youtube": "https://www.youtube.com/results?search_query={query}",
    "github": "https://github.com/search?q={query}",
    "stackoverflow": "https://stackoverflow.com/search?q={query}",
}


def normalize_website_url(url: str) -> str:
    """Normalize shorthand names (`youtube`, `google.com`) into safe HTTP(S) URLs."""
    raw = url.strip()
    if not raw:
        raise ValueError("URL cannot be empty.")

    lowered = raw.lower().rstrip("/")
    if lowered in WEBSITE_SHORTHANDS:
        return WEBSITE_SHORTHANDS[lowered]

    parsed = urlparse(raw)
    if parsed.scheme:
        if parsed.scheme.lower() not in ("http", "https"):
            raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")
        return raw

    return f"https://{raw}"


def open_website(url: str) -> str:
    """Normalize shorthand or domain URL and open it in the default browser."""
    try:
        normalized = normalize_website_url(url)
    except ValueError as exc:
        return f"Error: {exc}"

    webbrowser.open(normalized)
    return f"Opened website: {normalized}"


def search_web(query: str, engine: str = "google") -> str:
    """Search Google, YouTube, GitHub, or Stack Overflow in the default browser."""
    cleaned_query = query.strip()
    if not cleaned_query:
        return "Error: Search query cannot be empty."

    engine_key = engine.strip().lower() or "google"
    template = SEARCH_ENGINE_URLS.get(engine_key)
    if template is None:
        supported = ", ".join(sorted(SEARCH_ENGINE_URLS))
        return f"Error: Unsupported search engine '{engine}'. Supported: {supported}."

    target_url = template.format(query=quote_plus(cleaned_query))
    webbrowser.open(target_url)
    return f"Searched {engine_key} for: {cleaned_query}"


from vayu.tools.browser_profiles import (  # noqa: E402
    create_browser_profile,
    discover_browser_profiles,
    list_browser_profiles,
    open_in_browser,
    resolve_profile_directory,
)

__all__ = [
    "SEARCH_ENGINE_URLS",
    "WEBSITE_SHORTHANDS",
    "create_browser_profile",
    "discover_browser_profiles",
    "list_browser_profiles",
    "normalize_website_url",
    "open_in_browser",
    "open_website",
    "resolve_profile_directory",
    "search_web",
]
