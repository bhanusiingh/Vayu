"""Safe Windows 11 filesystem tools with alias resolution and system-path guards."""

from __future__ import annotations

import os
from pathlib import Path

from send2trash import send2trash


def get_folder_aliases() -> dict[str, Path]:
    """Return dynamic folder alias mappings resolved against current `Path.home()`."""
    home = Path.home()
    return {
        "desktop": home / "Desktop",
        "downloads": home / "Downloads",
        "documents": home / "Documents",
        "pictures": home / "Pictures",
        "videos": home / "Videos",
        "music": home / "Music",
        "projects": Path(r"C:\Projects"),
        "home": home,
    }


def _protected_windows_roots() -> tuple[Path, ...]:
    roots = [
        Path(os.environ.get("SystemRoot", r"C:\Windows")),
        Path(r"C:\Windows"),
        Path(r"C:\Program Files"),
        Path(r"C:\Program Files (x86)"),
        Path(r"C:\ProgramData"),
    ]
    return tuple(r.resolve(strict=False) for r in roots)


def _is_relative_case_insensitive(path: Path, parent: Path) -> bool:
    norm_path = os.path.normcase(str(path.resolve(strict=False)))
    norm_parent = os.path.normcase(str(parent.resolve(strict=False)))
    try:
        return Path(norm_path).is_relative_to(Path(norm_parent))
    except ValueError:
        return False


def is_protected_path(target: Path) -> bool:
    """Return True if `target` falls inside protected Windows system directories."""
    resolved = target.resolve(strict=False)
    for root in _protected_windows_roots():
        if _is_relative_case_insensitive(resolved, root):
            return True
    return False


def _is_unsafe_delete_root(target: Path) -> bool:
    """Block deleting drive roots or the user's home directory root."""
    resolved = target.resolve(strict=False)
    norm_target = os.path.normcase(str(resolved))
    if resolved.anchor and norm_target == os.path.normcase(resolved.anchor):
        return True
    if norm_target == os.path.normcase(str(Path.home().resolve(strict=False))):
        return True
    return is_protected_path(resolved)


def resolve_user_path(raw_path: str) -> Path:
    """Resolve Vayu folder aliases (`desktop/notes.txt`, `~`, `projects`) to absolute Paths."""
    cleaned = raw_path.strip().strip('"').strip("'")
    if not cleaned:
        raise ValueError("Path cannot be empty.")

    home = Path.home()
    normalized = cleaned.replace("\\", "/")

    if normalized == "~":
        return home.resolve(strict=False)
    if normalized.startswith("~/"):
        return (home / normalized[2:]).resolve(strict=False)

    aliases = get_folder_aliases()
    head, sep, tail = normalized.partition("/")
    alias_target = aliases.get(head.lower())
    if alias_target is not None:
        if sep and tail:
            return (alias_target / tail).resolve(strict=False)
        return alias_target.resolve(strict=False)

    return Path(cleaned).expanduser().resolve(strict=False)


def open_folder(folder_path: str) -> str:
    """Open a resolved folder in Windows File Explorer."""
    try:
        resolved = resolve_user_path(folder_path)
    except ValueError as exc:
        return f"Error: {exc}"

    if not resolved.exists():
        return f"Error: Folder does not exist: {resolved}"
    if not resolved.is_dir():
        return f"Error: Path is not a directory: {resolved}"

    os.startfile(str(resolved))
    return f"Opened folder: {resolved}"


def list_directory(folder_path: str = "home", max_items: int = 30) -> str:
    """List directory contents (folders first, then files) up to `max_items`."""
    try:
        resolved = resolve_user_path(folder_path)
    except ValueError as exc:
        return f"Error: {exc}"

    if not resolved.exists():
        return f"Error: Directory does not exist: {resolved}"
    if not resolved.is_dir():
        return f"Error: Path is not a directory: {resolved}"

    limit = max(1, min(int(max_items), 200))
    entries = sorted(
        resolved.iterdir(),
        key=lambda p: (not p.is_dir(), p.name.lower()),
    )
    total = len(entries)
    if total == 0:
        return f"Directory is empty: {resolved}"

    lines = [f"Contents of {resolved} ({total} items):"]
    for entry in entries[:limit]:
        if entry.is_dir():
            lines.append(f"[DIR]  {entry.name}")
        else:
            try:
                size = entry.stat().st_size
                lines.append(f"[FILE] {entry.name} ({size} bytes)")
            except OSError:
                lines.append(f"[FILE] {entry.name}")

    if total > limit:
        lines.append(f"... and {total - limit} more items.")
    return "\n".join(lines)


def create_and_write_file(file_path: str, content: str, overwrite: bool = False) -> str:
    """Create a UTF-8 text file (and parent dirs), guarding system paths and overwrites."""
    try:
        resolved = resolve_user_path(file_path)
    except ValueError as exc:
        return f"Error: {exc}"

    if is_protected_path(resolved):
        return f"Blocked: Cannot write to protected Windows system path '{resolved}'."

    if resolved.exists():
        if resolved.is_dir():
            return f"Error: Target path is a directory: {resolved}"
        if not overwrite:
            return (
                f"File already exists at '{resolved}'. "
                "Ask the user for confirmation before overwriting with overwrite=True."
            )

    resolved.parent.mkdir(parents=True, exist_ok=True)
    existed = resolved.exists()
    resolved.write_text(content, encoding="utf-8")
    action = "Overwrote" if existed else "Created and wrote"
    return f"{action} {len(content)} characters to '{resolved}'."


def append_to_file(file_path: str, content: str) -> str:
    """Append UTF-8 text to a file, creating parent folders if needed and guarding system paths."""
    try:
        resolved = resolve_user_path(file_path)
    except ValueError as exc:
        return f"Error: {exc}"

    if is_protected_path(resolved):
        return f"Blocked: Cannot append to protected Windows system path '{resolved}'."
    if resolved.exists() and resolved.is_dir():
        return f"Error: Target path is a directory: {resolved}"

    resolved.parent.mkdir(parents=True, exist_ok=True)
    with resolved.open("a", encoding="utf-8") as fh:
        fh.write(content)
    return f"Appended {len(content)} characters to '{resolved}'."


def read_file(file_path: str, max_chars: int = 8000) -> str:
    """Read a UTF-8 text file safely up to `max_chars` characters."""
    try:
        resolved = resolve_user_path(file_path)
    except ValueError as exc:
        return f"Error: {exc}"

    if not resolved.exists():
        return f"Error: File does not exist: {resolved}"
    if not resolved.is_file():
        return f"Error: Path is not a file: {resolved}"

    limit = max(1, int(max_chars))
    with resolved.open("r", encoding="utf-8", errors="replace") as fh:
        text = fh.read(limit + 1)

    if len(text) > limit:
        return text[:limit] + "\n...[truncated]"
    return text


def delete_path(path: str) -> str:
    """Move a file or directory safely to the Windows Recycle Bin using `send2trash`."""
    try:
        resolved = resolve_user_path(path)
    except ValueError as exc:
        return f"Error: {exc}"

    if _is_unsafe_delete_root(resolved):
        return f"Blocked: Cannot delete protected system or root path '{resolved}'."

    if not resolved.exists():
        return f"Error: Path does not exist: {resolved}"

    send2trash(str(resolved))
    return f"Moved to Recycle Bin: {resolved}"
