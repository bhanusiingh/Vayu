"""Desktop & system tool registry and built-in Windows 11 tools."""

from vayu.tools.active_input import (
    read_active_textbox,
    read_selected_text,
    write_to_active_textbox,
    write_where_i_click,
)
from vayu.tools.browser_controller import BrowserController
from vayu.tools.browser_profiles import (
    create_browser_profile,
    discover_browser_profiles,
    list_browser_profiles,
    open_in_browser,
    resolve_profile_directory,
)
from vayu.tools.builtin import build_default_registry
from vayu.tools.desktop_control import close_browser_tab, find_windows, focus_window
from vayu.tools.memory_tools import forget_fact, recall_memory, remember_fact
from vayu.tools.registry import ToolHandler, ToolRegistry
from vayu.tools.web_reader import extract_readable_text, fetch_webpage_text, web_search_snippets
from vayu.tools.whatsapp import send_whatsapp_message

__all__ = [
    "BrowserController",
    "ToolHandler",
    "ToolRegistry",
    "build_default_registry",
    "close_browser_tab",
    "create_browser_profile",
    "discover_browser_profiles",
    "extract_readable_text",
    "fetch_webpage_text",
    "find_windows",
    "focus_window",
    "forget_fact",
    "list_browser_profiles",
    "open_in_browser",
    "read_active_textbox",
    "read_selected_text",
    "recall_memory",
    "remember_fact",
    "resolve_profile_directory",
    "send_whatsapp_message",
    "web_search_snippets",
    "write_to_active_textbox",
    "write_where_i_click",
]
