"""Hardened Windows 11 System File Deletion & Write Protection Shield."""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

FILE_ATTRIBUTE_SYSTEM = 0x4
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

PROTECTED_OS_DIRS: tuple[str, ...] = (
    r"C:\Windows",
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    r"C:\ProgramData",
    r"C:\Recovery",
    r"C:\Boot",
    r"C:\PerfLogs",
    r"C:\$Recycle.Bin",
    r"C:\System Volume Information",
    r"C:\Drivers",
    r"C:\Intel",
    r"C:\NVIDIA",
    r"C:\AMD",
    r"C:\MSOCache",
)

PROTECTED_FILENAMES: frozenset[str] = frozenset(
    {
        "ntuser.dat",
        "pagefile.sys",
        "hiberfil.sys",
        "swapfile.sys",
        "bootmgr",
        "bootnxt",
        "desktop.ini",
        "thumbs.db",
    }
)

PROTECTED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".sys",
        ".drv",
        ".dll",
        ".efi",
        ".cat",
        ".mui",
        ".ocx",
        ".cpl",
        ".msc",
        ".reg",
        ".inf",
    }
)

PROTECTED_HOME_SUBDIRS: tuple[str, ...] = (
    "Desktop",
    "Documents",
    "Downloads",
    "Pictures",
    "Videos",
    "Music",
    "OneDrive",
)

SENSITIVE_USER_DIRS: tuple[str, ...] = (
    "AppData",
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
)


def _norm_case(path: Path) -> str:
    return os.path.normcase(str(path))


def _is_equal_ci(a: Path, b: Path) -> bool:
    return _norm_case(a) == _norm_case(b)


def _is_relative_ci(path: Path, parent: Path) -> bool:
    try:
        return Path(_norm_case(path)).is_relative_to(Path(_norm_case(parent)))
    except ValueError:
        return False


def get_win32_file_attributes(path: Path) -> int:
    """Query Win32 file attributes (`GetFileAttributesW`); returns INVALID_FILE_ATTRIBUTES if N/A."""
    if sys.platform != "win32":
        return INVALID_FILE_ATTRIBUTES
    try:
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        return int(attrs) & 0xFFFFFFFF
    except Exception:
        return INVALID_FILE_ATTRIBUTES


def _os_protected_roots() -> tuple[Path, ...]:
    roots = [Path(p) for p in PROTECTED_OS_DIRS]
    sys_root = os.environ.get("SystemRoot")
    if sys_root:
        roots.append(Path(sys_root))
    return tuple(r.resolve(strict=False) for r in roots)


def _vayu_protected_roots() -> tuple[Path, ...]:
    # src/vayu/tools/safety.py -> parents[1] is vayu package, parents[3] is project root
    safety_file = Path(__file__).resolve()
    pkg_root = safety_file.parents[1]
    proj_root = safety_file.parents[3]
    explicit = Path(r"C:\Projects\Vayu").resolve(strict=False)
    return tuple(dict.fromkeys((proj_root, pkg_root, explicit)))


def is_protected_write_path(path: Path) -> tuple[bool, str]:
    """Check whether writing to `path` must be blocked."""
    resolved = path.resolve(strict=False)

    for root in _os_protected_roots():
        if _is_relative_ci(resolved, root):
            return True, f"Protected Windows system path '{resolved}'."

    if resolved.name.lower() in PROTECTED_FILENAMES:
        return True, f"Protected system filename '{resolved.name}'."

    if resolved.suffix.lower() in PROTECTED_EXTENSIONS:
        return True, f"Protected system file extension '{resolved.suffix}'."

    for part in resolved.parts:
        if part.lower() in (".git", ".venv"):
            return True, f"Protected repository/environment path '{resolved}'."

    return False, ""


def validate_safe_to_delete(path: Path) -> tuple[bool, str]:
    """Multi-layer deletion shield. Returns `(is_safe, reason_if_blocked)`."""
    # Check raw lexical target for reparse point / symlink BEFORE resolving through it
    raw_abs = Path(os.path.abspath(str(path)))
    for candidate_attr_path in (raw_abs,):
        attrs = get_win32_file_attributes(candidate_attr_path)
        if attrs != INVALID_FILE_ATTRIBUTES:
            if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                return False, f"Blocked: '{path}' is a Windows reparse point / symlink."
            if attrs & FILE_ATTRIBUTE_SYSTEM:
                return False, f"Blocked: '{path}' has the Windows FILE_ATTRIBUTE_SYSTEM flag."

    if raw_abs.is_symlink():
        return False, f"Blocked: '{path}' is a symbolic link."

    resolved = path.resolve(strict=False)

    # Also check Win32 attributes on resolved target
    resolved_attrs = get_win32_file_attributes(resolved)
    if resolved_attrs != INVALID_FILE_ATTRIBUTES:
        if resolved_attrs & FILE_ATTRIBUTE_REPARSE_POINT:
            return False, f"Blocked: '{resolved}' is a Windows reparse point."
        if resolved_attrs & FILE_ATTRIBUTE_SYSTEM:
            return False, f"Blocked: '{resolved}' has the Windows FILE_ATTRIBUTE_SYSTEM flag."

    # 1. Drive roots (C:\, D:\, etc.)
    if resolved.anchor and _is_equal_ci(resolved, Path(resolved.anchor)):
        return False, f"Blocked: Cannot delete drive root '{resolved}'."

    # 2. Protected Windows OS directories
    for root in _os_protected_roots():
        if _is_relative_ci(resolved, root):
            return False, f"Blocked: Cannot delete protected Windows OS path '{resolved}'."

    # 3. Critical user profile roots & sensitive folders
    home = Path.home().resolve(strict=False)
    users_root = Path(r"C:\Users").resolve(strict=False)
    if _is_equal_ci(resolved, users_root):
        return False, f"Blocked: Cannot delete '{resolved}'."
    if _is_equal_ci(resolved, home):
        return False, f"Blocked: Cannot delete user home directory '{resolved}'."

    # Top-level standard user folders themselves (items *inside* them remain deletable)
    top_level_protected = [home / sub for sub in PROTECTED_HOME_SUBDIRS]
    top_level_protected.extend([home / "Projects", Path(r"C:\Projects").resolve(strict=False)])
    for folder in top_level_protected:
        if _is_equal_ci(resolved, folder.resolve(strict=False)):
            return False, f"Blocked: Cannot delete top-level user folder '{resolved}' itself."

    # Sensitive directories (AppData, .ssh, .gnupg, .aws, .kube, browser profiles)
    sys_temp = Path(tempfile.gettempdir()).resolve(strict=False)
    for sensitive in SENSITIVE_USER_DIRS:
        if _is_relative_ci(resolved, (home / sensitive).resolve(strict=False)):
            return False, f"Blocked: Cannot delete inside sensitive user directory '{resolved}'."
        if sensitive != "AppData" and any(part.lower() == sensitive.lower() for part in resolved.parts):
            return False, f"Blocked: Cannot delete inside '{sensitive}' path '{resolved}'."

    if _is_equal_ci(resolved, sys_temp):
        return False, f"Blocked: Cannot delete system temp directory '{resolved}'."

    # Protect real Windows AppData locations (while allowing temp test directories inside %TEMP%)
    real_appdata_roots = [
        p.resolve(strict=False)
        for p in (
            Path(os.environ["USERPROFILE"]) / "AppData" if os.environ.get("USERPROFILE") else None,
            Path(os.environ["APPDATA"]) if os.environ.get("APPDATA") else None,
            Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else None,
        )
        if p is not None
    ]
    for appdata_root in real_appdata_roots:
        if _is_relative_ci(resolved, appdata_root) and not _is_relative_ci(resolved, sys_temp):
            return False, f"Blocked: Cannot delete inside AppData path '{resolved}'."

    local_app_data = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
    for browser_data in (
        local_app_data / "Google" / "Chrome" / "User Data",
        local_app_data / "BraveSoftware" / "Brave-Browser" / "User Data",
        local_app_data / "Microsoft" / "Edge" / "User Data",
    ):
        if _is_relative_ci(resolved, browser_data.resolve(strict=False)):
            return False, f"Blocked: Cannot delete browser profile data '{resolved}'."

    # 4. Protected system filenames & extensions anywhere on disk
    lower_name = resolved.name.lower()
    if lower_name in PROTECTED_FILENAMES or lower_name.startswith("ntuser.dat"):
        return False, f"Blocked: Cannot delete protected system file '{resolved.name}'."
    if resolved.suffix.lower() in PROTECTED_EXTENSIONS:
        return False, f"Blocked: Cannot delete system file type '{resolved.suffix}' ({resolved})."

    # 5. Self-protection: Vayu repo, package root, .venv, .git, .vayu_browser_profile
    for vayu_root in _vayu_protected_roots():
        if _is_relative_ci(resolved, vayu_root):
            return False, f"Blocked: Cannot delete Vayu's own project files '{resolved}'."

    for part in resolved.parts:
        if part.lower() in (".git", ".venv", ".vayu_browser_profile"):
            return False, f"Blocked: Cannot delete protected directory/item '{resolved}'."

    return True, ""


def requires_tool_confirmation(tool_name: str, tool_args: dict[str, Any] | None = None) -> bool:
    """Return True when a dynamic argument combination (e.g. system sleep) needs confirmation."""
    args = tool_args or {}
    if tool_name == "system_toggle":
        target = " ".join(str(args.get("target", "")).strip().lower().split())
        action = " ".join(str(args.get("action", "")).strip().lower().split())
        if target == "sleep" or (target == "power" and action == "sleep"):
            return True
    return False
