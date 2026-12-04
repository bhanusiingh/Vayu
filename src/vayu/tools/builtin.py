"""Built-in Windows 11 tool registration bundle for Vayu."""

from __future__ import annotations

from vayu.config import Settings, get_settings
from vayu.memory.store import MemoryStore
from vayu.tools.browser import (
    list_browser_profiles,
    navigate_current_tab,
    open_in_browser,
    open_website,
    search_web,
)
from vayu.tools.browser_controller import BrowserController
from vayu.tools.browser_profiles import create_browser_profile
from vayu.tools.active_input import (
    read_active_textbox,
    read_selected_text,
    write_to_active_textbox,
    write_where_i_click,
)
from vayu.tools.desktop_control import close_browser_tab
from vayu.tools.whatsapp import send_whatsapp_message
from vayu.tools.filesystem import (
    append_to_file,
    create_and_write_file,
    delete_path,
    list_directory,
    open_folder,
    read_file,
)
from vayu.tools.memory_tools import forget_fact, recall_memory, remember_fact
from vayu.tools.registry import ToolRegistry
from vayu.tools.cursor_control import (
    configure_cursor_controller,
    mouse_action,
    set_cursor_mode,
)
from vayu.tools.screen_grounding import click_screen_text, click_target_id, click_ui_element
from vayu.tools.system import (
    get_current_time,
    get_system_info,
    open_app,
    read_clipboard,
    write_clipboard,
)
from vayu.tools.system_toggles import system_toggle
from vayu.tools.web_reader import fetch_webpage_text, web_search_snippets
from vayu.vision.capture import save_screenshot


def build_default_registry(
    settings: Settings | None = None,
    *,
    browser_controller: BrowserController | None = None,
    memory_store: MemoryStore | None = None,
) -> ToolRegistry:
    """Construct and populate Vayu's default Windows, browser, vision, and memory ToolRegistry."""
    cfg = settings or get_settings()
    controller = browser_controller or BrowserController(
        profile_dir=cfg.BROWSER_PROFILE_DIR,
        idle_timeout_sec=cfg.BROWSER_IDLE_TIMEOUT_SEC,
        headless=cfg.BROWSER_HEADLESS,
        nav_timeout_ms=cfg.BROWSER_NAV_TIMEOUT_MS,
    )
    active_store = memory_store or MemoryStore(":memory:")

    registry = ToolRegistry()
    # Store references so CLI / shutdown hooks can cleanly close lazy Playwright & SQLite store
    registry.browser_controller = controller  # type: ignore[attr-defined]
    registry.memory_store = active_store  # type: ignore[attr-defined]

    registry.register(
        name="open_folder",
        description="Open a local Windows folder (supports aliases like desktop, downloads, documents, projects, home, or a full path) in File Explorer.",
        parameters={
            "type": "object",
            "properties": {
                "folder_path": {
                    "type": "string",
                    "description": "Folder alias (e.g. 'downloads', 'desktop', 'projects') or Windows path.",
                }
            },
            "required": ["folder_path"],
        },
        handler=open_folder,
    )

    registry.register(
        name="list_directory",
        description="List files and subdirectories inside a folder to inspect contents before acting.",
        parameters={
            "type": "object",
            "properties": {
                "folder_path": {
                    "type": "string",
                    "description": "Folder alias or Windows path (default: 'home').",
                },
                "max_items": {
                    "type": "integer",
                    "description": "Maximum number of entries to return (default: 30).",
                },
            },
            "required": ["folder_path"],
        },
        handler=list_directory,
    )

    registry.register(
        name="create_and_write_file",
        description="Create a new UTF-8 text file (supports aliases like 'desktop/notes.txt') and write content to it. Blocks system paths and asks before overwriting.",
        parameters={
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Destination file path or alias path such as 'desktop/notes.txt'.",
                },
                "content": {
                    "type": "string",
                    "description": "UTF-8 text content to write to the file.",
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "Set true only if user explicitly confirmed overwriting an existing file.",
                },
            },
            "required": ["file_path", "content"],
        },
        handler=create_and_write_file,
    )

    registry.register(
        name="append_to_file",
        description="Append UTF-8 text to an existing or new file (supports aliases like 'desktop/notes.txt').",
        parameters={
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Target file path or alias path.",
                },
                "content": {
                    "type": "string",
                    "description": "Text content to append.",
                },
            },
            "required": ["file_path", "content"],
        },
        handler=append_to_file,
    )

    registry.register(
        name="read_file",
        description="Read UTF-8 text content from a local file safely.",
        parameters={
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "File path or alias path to read.",
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Maximum characters to read (default: 8000).",
                },
            },
            "required": ["file_path"],
        },
        handler=read_file,
    )

    registry.register(
        name="delete_path",
        description="Move a local file or folder to the Windows Recycle Bin safely. Requires explicit user confirmation.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File or folder path to move to Recycle Bin.",
                }
            },
            "required": ["path"],
        },
        handler=delete_path,
        requires_confirmation=True,
    )

    registry.register(
        name="open_website",
        description="Open a website URL or shorthand name (youtube, github, gmail, google, whatsapp) in the system default browser. If the user specifies Chrome, Brave, Edge, or a browser profile, ALWAYS use open_in_browser instead.",
        parameters={
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Website shorthand or URL/domain to open.",
                }
            },
            "required": ["url"],
        },
        handler=open_website,
    )

    registry.register(
        name="open_in_browser",
        description="Launch Chrome, Brave, or Edge natively with an optional user profile name (bypasses the profile picker via --profile-directory) and optional website URL. ALWAYS use this whenever a specific browser or profile is requested.",
        parameters={
            "type": "object",
            "properties": {
                "browser": {
                    "type": "string",
                    "enum": ["chrome", "brave", "edge"],
                    "description": "Target browser ('chrome', 'brave', or 'edge').",
                },
                "url": {
                    "type": "string",
                    "description": "Optional website shorthand or URL to open.",
                },
                "profile": {
                    "type": "string",
                    "description": "Optional profile display name, Google account name (e.g., 'Bhanu'), or 'guest' for Guest mode.",
                },
            },
            "required": ["browser"],
        },
        handler=open_in_browser,
    )

    registry.register(
        name="list_browser_profiles",
        description="List discovered Windows profile names and directories for Chrome, Brave, or Edge.",
        parameters={
            "type": "object",
            "properties": {
                "browser": {
                    "type": "string",
                    "enum": ["chrome", "brave", "edge"],
                    "description": "Browser to inspect (default: 'chrome').",
                }
            },
            "required": [],
        },
        handler=list_browser_profiles,
    )

    registry.register(
        name="search_web",
        description="Search Google, YouTube, GitHub, or Stack Overflow visually in the default browser.",
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query text.",
                },
                "engine": {
                    "type": "string",
                    "enum": ["google", "youtube", "github", "stackoverflow"],
                    "description": "Target search engine (default: 'google').",
                },
            },
            "required": ["query"],
        },
        handler=search_web,
    )

    def _play_youtube_video(query: str) -> str:
        res = controller.play_youtube(query)
        if not res.get("success"):
            return f"Error: {res.get('error', 'Failed to play YouTube video.')}"
        return f"Playing YouTube video: {res.get('title', query)} ({res.get('url', '')})"

    registry.register(
        name="play_youtube_video",
        description="Search YouTube in Vayu's interactive browser and automatically start playing the first matching video.",
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Video title, artist, or topic to play on YouTube.",
                }
            },
            "required": ["query"],
        },
        handler=_play_youtube_video,
    )

    registry.register(
        name="browser_control",
        description="Control the active Vayu Playwright browser tab (pause, play, resume, mute, unmute, fullscreen, scroll_down, scroll_up, back, forward, reload, close).",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "pause",
                        "play",
                        "resume",
                        "mute",
                        "unmute",
                        "fullscreen",
                        "scroll_down",
                        "scroll_up",
                        "back",
                        "forward",
                        "reload",
                        "close",
                    ],
                    "description": "Media or navigation control action.",
                }
            },
            "required": ["action"],
        },
        handler=controller.control,
    )

    def _read_webpage(url: str = "", max_chars: int = 8000) -> str:
        res = (
            fetch_webpage_text(url, max_chars=max_chars, controller=controller)
            if url.strip()
            else controller.get_active_page_text(max_chars=max_chars)
        )
        if not res.get("success"):
            return f"Error: {res.get('error', 'Failed to read webpage.')}"
        title = res.get("title") or "(No title)"
        page_url = res.get("url") or url
        source = res.get("source") or "httpx"
        return f"Title: {title}\nURL: {page_url}\nSource: {source}\n\n{res.get('content', '')}"

    registry.register(
        name="read_webpage",
        description="Read clean article text from a webpage URL (fast HTTP-first extraction with Playwright fallback) or from the currently open Vayu browser tab when url is omitted.",
        parameters={
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Webpage URL to read; omit to read the active Playwright tab.",
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Maximum characters to extract (default: 8000).",
                },
            },
            "required": [],
        },
        handler=_read_webpage,
    )

    def _search_web_info(query: str, max_results: int = 5) -> str:
        snippets = web_search_snippets(query, max_results=max_results)
        if not snippets:
            return f"No web snippets found for: {query}"
        lines = [f"Web search results for '{query}':"]
        for idx, item in enumerate(snippets, start=1):
            lines.append(f"{idx}. {item['title']} ({item['url']})")
            if item.get("snippet"):
                lines.append(f"   {item['snippet']}")
        return "\n".join(lines)

    registry.register(
        name="search_web_info",
        description="Search the web silently via lightweight HTTP and return titles, URLs, and text snippets for Vayu to summarize.",
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query text.",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of results (default: 5).",
                },
            },
            "required": ["query"],
        },
        handler=_search_web_info,
    )

    registry.register(
        name="open_app",
        description=(
            "Launch ANY installed Windows 11 desktop app, Start Menu shortcut, or Microsoft Store/UWP app "
            "(e.g., WhatsApp, NitroSense, Spotify, Steam, Antigravity, VS Code, Calculator, Settings, Notepad, Explorer). "
            "Do NOT use this when opening a URL in a browser or selecting a browser profile — use open_in_browser instead."
        ),
        parameters={
            "type": "object",
            "properties": {
                "app_name": {
                    "type": "string",
                    "description": "Application name or common alias (e.g. 'WhatsApp', 'NitroSense', 'VS Code', 'Calculator').",
                }
            },
            "required": ["app_name"],
        },
        handler=open_app,
    )

    registry.register(
        name="get_system_info",
        description="Get live Windows system telemetry: CPU usage %, RAM GB, battery status, and C: drive free space.",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=get_system_info,
    )

    registry.register(
        name="get_current_time",
        description="Get the current local date, weekday, and time.",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=get_current_time,
    )

    registry.register(
        name="read_clipboard",
        description="Read the current text contents of the Windows clipboard.",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=read_clipboard,
    )

    registry.register(
        name="write_clipboard",
        description="Copy text onto the Windows clipboard.",
        parameters={
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "Text to place on the clipboard.",
                }
            },
            "required": ["text"],
        },
        handler=write_clipboard,
    )

    registry.register(
        name="system_toggle",
        description=(
            "Control 12 native Windows 11 quick system settings without opening PowerShell: "
            "hotspot (real WinRT SSID/passphrase), wifi, bluetooth, night_light, brightness (0-100), "
            "volume (0-100 / mute / unmute), mic_mute, dark_mode (dark / light), keep_awake, "
            "desktop_icons (hide / show), pin_window (always on top), and power (lock / screen_off / sleep)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": [
                        "hotspot",
                        "wifi",
                        "bluetooth",
                        "night_light",
                        "brightness",
                        "volume",
                        "mic_mute",
                        "dark_mode",
                        "keep_awake",
                        "desktop_icons",
                        "pin_window",
                        "power",
                    ],
                    "description": "System setting target to inspect or control.",
                },
                "action": {
                    "type": "string",
                    "description": (
                        "Action such as 'on', 'off', 'toggle', 'status', 'set', 'up', 'down', "
                        "'mute', 'unmute', 'dark', 'light', 'hide', 'show', 'lock', 'screen_off', or 'sleep'."
                    ),
                },
                "value": {
                    "type": "integer",
                    "description": "Numeric percentage (0-100) for brightness or volume 'set' actions.",
                },
            },
            "required": ["target"],
        },
        handler=system_toggle,
    )

    def _take_screenshot(file_path: str = "", mode: str = "screen") -> str:
        return save_screenshot(
            file_path=file_path,
            mode=mode,
            max_width=cfg.VISION_MAX_WIDTH,
            max_height=cfg.effective_vision_max_height(),
            quality=cfg.VISION_JPEG_QUALITY,
        )

    registry.register(
        name="take_screenshot",
        description="Capture a screenshot of the screen or active window and save it to disk (defaults to desktop).",
        parameters={
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Optional destination path or alias (e.g. 'desktop/shot.jpg').",
                },
                "mode": {
                    "type": "string",
                    "enum": ["screen", "window"],
                    "description": "Capture 'screen' or active 'window' (default: 'screen').",
                },
            },
            "required": [],
        },
        handler=_take_screenshot,
    )

    registry.register(
        name="create_browser_profile",
        description=(
            "Create a new persistent browser profile (Chrome, Brave, or Edge) with a custom display name "
            "and optionally open it immediately. Do NOT use this for Guest mode — use "
            "open_in_browser(browser=..., profile='guest') instead."
        ),
        parameters={
            "type": "object",
            "properties": {
                "browser": {
                    "type": "string",
                    "enum": ["chrome", "brave", "edge"],
                    "description": "Target browser ('chrome', 'brave', or 'edge').",
                },
                "profile_name": {
                    "type": "string",
                    "description": "Display name for the new browser profile (e.g., 'Work', 'Vayu').",
                },
                "open_now": {
                    "type": "boolean",
                    "description": "Whether to launch the browser immediately with the new profile (default: true).",
                },
            },
            "required": ["browser", "profile_name"],
        },
        handler=create_browser_profile,
    )

    def _close_browser_tab(target: str = "") -> str:
        return close_browser_tab(target=target, controller=controller)

    registry.register(
        name="close_browser_tab",
        description=(
            "Close an open browser tab (works for Chrome, Brave, Edge, and Vayu's Playwright browser). "
            "Pass target such as 'whatsapp', 'youtube', 'brave', 'chrome', or leave empty for the active tab."
        ),
        parameters={
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Optional site, page title keyword, or browser name; empty closes the active browser tab.",
                }
            },
            "required": [],
        },
        handler=_close_browser_tab,
    )

    def _send_whatsapp_message(contact: str, message: str, send: bool = True) -> str:
        return send_whatsapp_message(
            contact=contact,
            message=message,
            send=send,
            controller=controller,
        )

    registry.register(
        name="send_whatsapp_message",
        description=(
            "Open WhatsApp Web in Vayu's persistent session, search for a contact, type a message, "
            "and send it (requires user confirmation). If the user did not provide message text, ask them first."
        ),
        parameters={
            "type": "object",
            "properties": {
                "contact": {
                    "type": "string",
                    "description": "Recipient contact name or phone number on WhatsApp.",
                },
                "message": {
                    "type": "string",
                    "description": "Message text to send or draft.",
                },
                "send": {
                    "type": "boolean",
                    "description": "True (default) to send immediately after typing; false to draft only.",
                },
            },
            "required": ["contact", "message"],
        },
        handler=_send_whatsapp_message,
        requires_confirmation=True,
    )

    def _remember_fact(fact: str, category: str = "general") -> str:
        return remember_fact(fact=fact, category=category, store=active_store)

    registry.register(
        name="remember_fact",
        description=(
            "Save a persistent personal fact, preference, or note into long-term SQLite FTS5 memory "
            "(for example: name, preferred editor, recurring rules, project info)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "fact": {
                    "type": "string",
                    "description": "Fact or preference statement to remember across sessions.",
                },
                "category": {
                    "type": "string",
                    "description": "Optional short category tag (e.g. 'preferences', 'work', 'general').",
                },
            },
            "required": ["fact"],
        },
        handler=_remember_fact,
    )

    def _recall_memory(query: str = "") -> str:
        return recall_memory(query=query, store=active_store)

    registry.register(
        name="recall_memory",
        description="Search saved persistent facts and archived past conversation snippets via SQLite FTS5.",
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords or topic to search; leave empty to list recent saved facts.",
                }
            },
            "required": [],
        },
        handler=_recall_memory,
    )

    def _forget_fact(query: str) -> str:
        return forget_fact(query=query, store=active_store)

    registry.register(
        name="forget_fact",
        description="Remove saved fact(s) from persistent memory by numeric ID or descriptive query.",
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Fact ID (e.g. '2') or text keywords of the fact to forget.",
                }
            },
            "required": ["query"],
        },
        handler=_forget_fact,
    )

    registry.register(
        name="read_active_textbox",
        description=(
            "Losslessly read text from the user's last active non-Vayu chat box, input field, "
            "or editor window without taking a screenshot. Preserves clipboard."
        ),
        parameters={
            "type": "object",
            "properties": {
                "select_all": {
                    "type": "boolean",
                    "description": "True (default) to fall back to Ctrl+A + Ctrl+C if nothing is selected.",
                }
            },
            "required": [],
        },
        handler=read_active_textbox,
    )

    registry.register(
        name="write_to_active_textbox",
        description=(
            "Write, replace, or type text directly into the user's last active non-Vayu chat box, "
            "chat bar, search bar, or editor window cleanly via clipboard + Win32 paste. "
            "Keep submit=false unless the user explicitly asked to send/submit/press enter."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "Exact text to insert into the active input box or editor.",
                },
                "replace": {
                    "type": "boolean",
                    "description": "True (default) to clear existing draft before pasting; false to insert at cursor.",
                },
                "submit": {
                    "type": "boolean",
                    "description": "True only if user explicitly asked to send/submit/press Enter; false by default.",
                },
            },
            "required": ["text"],
        },
        handler=write_to_active_textbox,
    )

    registry.register(
        name="read_selected_text",
        description=(
            "Reads text currently highlighted/selected by the user's cursor via clipboard "
            "(Ctrl+C only, never Ctrl+A). NEVER use this when the user asks to 'select an option', "
            "'select the correct answer', choose an MCQ answer, or read the screen."
        ),
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=read_selected_text,
    )

    def _write_where_i_click(
        text: str,
        replace: bool = False,
        submit: bool = False,
    ) -> str:
        return write_where_i_click(text=text, replace=replace, submit=submit, settings=cfg)

    registry.register(
        name="write_where_i_click",
        description=(
            "Wait for the user to left-click inside ANY external field, chat box, or editor "
            "(Esc cancels), then paste `text` directly at the cursor while preserving clipboard."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "Text to paste where the user clicks.",
                },
                "replace": {
                    "type": "boolean",
                    "description": "False (default) inserts at clicked cursor; true clears existing field text first.",
                },
                "submit": {
                    "type": "boolean",
                    "description": "True only if user explicitly asked to send/submit/press Enter after pasting.",
                },
            },
            "required": ["text"],
        },
        handler=_write_where_i_click,
    )

    registry.register(
        name="navigate_current_tab",
        description=(
            "Navigate the open browser's CURRENT active tab (`Ctrl+L` -> URL -> `Enter`) "
            "instead of opening a new tab. Use when asked to open/go/write a URL in this/same/current tab."
        ),
        parameters={
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Target site shorthand (e.g. 'youtube', 'github') or full domain/URL.",
                }
            },
            "required": ["url"],
        },
        handler=navigate_current_tab,
    )

    configure_cursor_controller(cfg)

    registry.register(
        name="set_cursor_mode",
        description=(
            "Switch desktop pointer automation mode between 'virtual' (Vayu glowing stealth cursor "
            "with instant user cursor restore) and 'real' (direct hardware cursor control that yields to user movement)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["virtual", "real"],
                    "description": "Target cursor mode: 'virtual' or 'real'.",
                }
            },
            "required": ["mode"],
        },
        handler=set_cursor_mode,
    )

    def _llm_mouse_action(
        action: str,
        x: int | None = None,
        y: int | None = None,
        button: str = "left",
        dx: int = 0,
        dy: int = 0,
        scroll_amount: int = 0,
        coord_space: str = "norm1000",
    ) -> str:
        return mouse_action(
            action=action,
            x=x,
            y=y,
            button=button,
            dx=dx,
            dy=dy,
            scroll_amount=scroll_amount,
            coord_space=coord_space,
        )

    registry.register(
        name="mouse_action",
        description=(
            "Move, click, double-click, right-click, drag, scroll, or read desktop cursor coordinates. "
            "Defaults to normalized 0-1000 visual grid coordinates ('norm1000') for unlabeled icons/graphics. "
            "Prefer click_screen_text for visible text/MCQs or click_ui_element for window Chrome controls."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["move", "click", "double_click", "right_click", "drag", "scroll", "position"],
                    "description": "Pointer action to perform.",
                },
                "x": {"type": "integer", "description": "Horizontal coordinate (0-1000 in norm1000, or screen X pixel)."},
                "y": {"type": "integer", "description": "Vertical coordinate (0-1000 in norm1000, or screen Y pixel)."},
                "button": {
                    "type": "string",
                    "enum": ["left", "right", "middle"],
                    "description": "Mouse button (default 'left').",
                },
                "dx": {"type": "integer", "description": "Optional horizontal offset or drag delta X."},
                "dy": {"type": "integer", "description": "Optional vertical offset or drag delta Y."},
                "scroll_amount": {
                    "type": "integer",
                    "description": "Wheel scroll ticks (positive up, negative down).",
                },
                "coord_space": {
                    "type": "string",
                    "enum": ["norm1000", "pixel"],
                    "description": "Coordinate space: 'norm1000' (default 0-1000 grid) or exact physical 'pixel'.",
                },
            },
            "required": ["action"],
        },
        handler=_llm_mouse_action,
    )

    registry.register(
        name="click_screen_text",
        description=(
            "Locate ANY visible on-screen text (quiz options, buttons, links, labels) at full resolution via "
            "Windows 11 WinRT OCR and click its exact center cleanly. ALWAYS prefer this over guessing coordinates."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": (
                        "Short, unique 2-5 word visible phrase from the target option/button "
                        "(e.g. 'Just-in-Time', 'allocated on the stack'). Avoid multi-sentence paragraphs."
                    ),
                },
                "occurrence": {
                    "type": "integer",
                    "description": "1-based match index when the same text appears multiple times (default: 1).",
                },
                "button": {
                    "type": "string",
                    "enum": ["left", "right", "middle"],
                    "description": "Mouse button to click (default: 'left').",
                },
            },
            "required": ["text"],
        },
        handler=click_screen_text,
    )

    registry.register(
        name="click_ui_element",
        description=(
            "Locate an accessibility UI control or icon button (e.g. 'Close', 'Minimize', 'Maximize', "
            "'New Tab', 'Back', 'Send') via Windows 11 UIAutomation and click its exact BoundingRectangle center."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Control name or label (e.g. 'Close', 'Maximize', 'Submit').",
                },
                "window_title": {
                    "type": "string",
                    "description": "Optional window title substring to scope search (e.g. 'PowerShell', 'Brave').",
                },
            },
            "required": ["name"],
        },
        handler=click_ui_element,
    )

    registry.register(
        name="click_target_id",
        description=(
            "Click a pre-scanned numbered screen target [id] shown in the visual context list, "
            "and optionally type text into search/input bars and press Enter in one fast call."
        ),
        parameters={
            "type": "object",
            "properties": {
                "target_id": {
                    "type": "integer",
                    "description": "Numeric [id] from the pre-scanned screen target list.",
                },
                "button": {
                    "type": "string",
                    "enum": ["left", "right", "middle"],
                    "description": "Mouse button (default: 'left').",
                },
                "text_to_type": {
                    "type": "string",
                    "description": "Optional text to paste after clicking an input/search bar.",
                },
                "press_enter": {
                    "type": "boolean",
                    "description": "True to press Enter immediately after typing/clicking.",
                },
            },
            "required": ["target_id"],
        },
        handler=click_target_id,
    )

    return registry
