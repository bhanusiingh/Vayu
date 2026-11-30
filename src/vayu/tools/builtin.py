"""Built-in Windows 11 tool registration bundle for Vayu."""

from __future__ import annotations

from vayu.tools.browser import open_website, search_web
from vayu.tools.filesystem import (
    append_to_file,
    create_and_write_file,
    delete_path,
    list_directory,
    open_folder,
    read_file,
)
from vayu.tools.registry import ToolRegistry
from vayu.tools.system import (
    get_current_time,
    get_system_info,
    open_app,
    read_clipboard,
    write_clipboard,
)


def build_default_registry() -> ToolRegistry:
    """Construct and populate the default Phase 2 ToolRegistry."""
    registry = ToolRegistry()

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
        description="Open a website URL or shorthand name (youtube, github, gmail, google, whatsapp) in the default browser.",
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
        name="search_web",
        description="Search Google, YouTube, GitHub, or Stack Overflow for a query in the default browser.",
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

    registry.register(
        name="open_app",
        description="Launch an allowlisted Windows 11 application (notepad, calculator, vs code, terminal, powershell, explorer, task manager, settings, paint, brave, chrome, edge).",
        parameters={
            "type": "object",
            "properties": {
                "app_name": {
                    "type": "string",
                    "description": "Allowlisted application name.",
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

    return registry
