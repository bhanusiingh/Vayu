"""Browser and web-search tools for Vayu."""

from __future__ import annotations

import webbrowser
from urllib.parse import quote_plus, urlparse

from vayu.tools.desktop_control import (
    find_active_browser_window,
    open_url_in_existing_browser_tab,
    open_url_in_same_browser_tab,
)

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


def _try_open_in_active_browser(
    target_url: str,
    *,
    same_tab: bool = False,
) -> str | None:
    active = find_active_browser_window("")
    if active is None:
        return None
    hwnd, _title, browser_name = active
    opener = (
        open_url_in_same_browser_tab
        if same_tab
        else open_url_in_existing_browser_tab
    )
    if opener(hwnd, target_url):
        return browser_name
    return None


def navigate_current_tab(url: str) -> str:
    """Navigate the active browser's CURRENT tab via Ctrl+L -> paste URL -> Enter."""
    try:
        normalized = normalize_website_url(url)
    except ValueError as exc:
        return f"Error: {exc}"

    reused = _try_open_in_active_browser(normalized, same_tab=True)
    if reused is not None:
        return f"Navigated current {reused.title()} tab to {normalized}"

    webbrowser.open(normalized)
    return f"No active browser tab found; opened website: {normalized}"


open_in_current_tab = navigate_current_tab


def open_website(url: str) -> str:
    """Open URL as a new tab in the active browser window if open, else system default."""
    try:
        normalized = normalize_website_url(url)
    except ValueError as exc:
        return f"Error: {exc}"

    reused = _try_open_in_active_browser(normalized)
    if reused is not None:
        return f"Opened website in existing {reused.title()} window tab: {normalized}"

    webbrowser.open(normalized)
    return f"Opened website: {normalized}"


def search_web(query: str, engine: str = "google") -> str:
    """Search Google, YouTube, GitHub, or Stack Overflow in an active browser tab or default."""
    cleaned_query = query.strip()
    if not cleaned_query:
        return "Error: Search query cannot be empty."

    engine_key = engine.strip().lower() or "google"
    template = SEARCH_ENGINE_URLS.get(engine_key)
    if template is None:
        supported = ", ".join(sorted(SEARCH_ENGINE_URLS))
        return f"Error: Unsupported search engine '{engine}'. Supported: {supported}."

    target_url = template.format(query=quote_plus(cleaned_query))
    reused = _try_open_in_active_browser(target_url)
    if reused is not None:
        return f"Searched {engine_key} in existing {reused.title()} window tab for: {cleaned_query}"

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
    "navigate_current_tab",
    "normalize_website_url",
    "open_in_browser",
    "open_in_current_tab",
    "open_website",
    "resolve_profile_directory",
    "search_web",
]
