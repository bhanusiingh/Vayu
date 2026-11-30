"""Desktop & system tool registry and built-in Windows 11 tools."""

from vayu.tools.browser_controller import BrowserController
from vayu.tools.browser_profiles import (
    discover_browser_profiles,
    list_browser_profiles,
    open_in_browser,
    resolve_profile_directory,
)
from vayu.tools.builtin import build_default_registry
from vayu.tools.registry import ToolHandler, ToolRegistry
from vayu.tools.web_reader import extract_readable_text, fetch_webpage_text, web_search_snippets

__all__ = [
    "BrowserController",
    "ToolHandler",
    "ToolRegistry",
    "build_default_registry",
    "discover_browser_profiles",
    "extract_readable_text",
    "fetch_webpage_text",
    "list_browser_profiles",
    "open_in_browser",
    "resolve_profile_directory",
    "web_search_snippets",
]
