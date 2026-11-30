"""Native Windows browser profile discovery and `--profile-directory` launching."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse

_BROWSER_ALIASES: dict[str, str] = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "brave": "brave",
    "brave browser": "brave",
    "edge": "edge",
    "msedge": "edge",
    "microsoft edge": "edge",
}

_LOCAL_STATE_REL_PATHS: dict[str, tuple[str, ...]] = {
    "chrome": ("Google", "Chrome", "User Data", "Local State"),
    "brave": ("BraveSoftware", "Brave-Browser", "User Data", "Local State"),
    "edge": ("Microsoft", "Edge", "User Data", "Local State"),
}

_EXE_CANDIDATES: dict[str, tuple[str, ...]] = {
    "chrome": (
        "chrome.exe",
        "chrome",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    ),
    "brave": (
        "brave.exe",
        "brave",
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
    ),
    "edge": (
        "msedge.exe",
        "msedge",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe",
    ),
}

_LOCAL_URL_SHORTHANDS: dict[str, str] = {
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


def normalize_browser_name(browser: str) -> str:
    """Normalize browser aliases to `'chrome'`, `'brave'`, or `'edge'`."""
    key = " ".join(browser.strip().lower().split())
    canonical = _BROWSER_ALIASES.get(key)
    if canonical is None:
        raise ValueError(f"Unsupported browser '{browser}'. Supported: chrome, brave, edge.")
    return canonical


def get_local_state_path(browser: str) -> Path:
    """Return the Windows `Local State` JSON path for `chrome`, `brave`, or `edge`."""
    canonical = normalize_browser_name(browser)
    local_app_data = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    return local_app_data.joinpath(*_LOCAL_STATE_REL_PATHS[canonical])


def _profile_sort_key(entry: dict[str, str]) -> tuple[int, str]:
    directory = entry["directory"]
    if directory == "Default":
        return (0, directory)
    if directory.startswith("Profile "):
        suffix = directory[len("Profile ") :]
        if suffix.isdigit():
            return (1, f"{int(suffix):06d}")
    return (2, directory.lower())


def discover_browser_profiles(
    browser: str,
    *,
    local_state_path: Path | None = None,
) -> list[dict[str, str]]:
    """Parse Chromium `Local State` JSON into discovered profile metadata dicts."""
    path = local_state_path or get_local_state_path(browser)
    if not path.is_file():
        return []

    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return []

    info_cache = (data.get("profile") or {}).get("info_cache") or {}
    if not isinstance(info_cache, dict):
        return []

    profiles: list[dict[str, str]] = []
    for directory, info in info_cache.items():
        if not isinstance(info, dict):
            continue
        profiles.append(
            {
                "directory": str(directory),
                "name": str(info.get("name") or directory),
                "gaia_name": str(info.get("gaia_name") or ""),
                "user_name": str(info.get("user_name") or ""),
            }
        )

    profiles.sort(key=_profile_sort_key)
    return profiles


def resolve_profile_directory(
    browser: str,
    query: str,
    *,
    profiles: list[dict[str, str]] | None = None,
    local_state_path: Path | None = None,
) -> dict[str, str] | None:
    """Fuzzy case-insensitive match for a browser profile (`name`, `gaia_name`, `directory`)."""
    cleaned = " ".join(query.strip().split())
    if cleaned.lower().endswith(" profile"):
        cleaned = cleaned[:-8].strip()
    if not cleaned:
        return None

    candidates = (
        profiles
        if profiles is not None
        else discover_browser_profiles(browser, local_state_path=local_state_path)
    )
    if not candidates:
        return None

    q = cleaned.lower()

    # 1. Exact match on display name, gaia_name, user_name, or directory
    for entry in candidates:
        for field in ("name", "gaia_name", "user_name", "directory"):
            if entry.get(field, "").strip().lower() == q:
                return entry

    # 2. Prefix match (e.g. "bhanu" -> "Bhanu Singh")
    for entry in candidates:
        for field in ("name", "gaia_name", "user_name", "directory"):
            val = entry.get(field, "").strip().lower()
            if val.startswith(q):
                return entry

    # 3. Substring match
    for entry in candidates:
        for field in ("name", "gaia_name", "user_name", "directory"):
            val = entry.get(field, "").strip().lower()
            if q in val:
                return entry

    return None


def find_browser_executable(browser: str) -> str | None:
    """Locate the native Windows executable for Chrome, Brave, or Edge."""
    canonical = normalize_browser_name(browser)
    for candidate in _EXE_CANDIDATES[canonical]:
        expanded = os.path.expandvars(candidate)
        if os.path.sep in expanded or "/" in expanded:
            if Path(expanded).is_file():
                return expanded
        else:
            found = shutil.which(expanded)
            if found:
                return found
    return None


def _normalize_optional_url(url: str) -> str:
    raw = url.strip()
    if not raw:
        return ""
    lowered = raw.lower().rstrip("/")
    if lowered in _LOCAL_URL_SHORTHANDS:
        return _LOCAL_URL_SHORTHANDS[lowered]
    parsed = urlparse(raw)
    if parsed.scheme:
        if parsed.scheme.lower() not in ("http", "https"):
            raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")
        return raw
    return f"https://{raw}"


def build_browser_launch_args(
    executable: str,
    *,
    url: str = "",
    profile_directory: str = "",
) -> list[str]:
    """Construct safe `subprocess.Popen` argv list with optional `--profile-directory` and URL."""
    argv = [executable]
    if profile_directory:
        argv.append(f"--profile-directory={profile_directory}")
    if url:
        argv.append(url)
    return argv


def list_browser_profiles(browser: str = "chrome") -> str:
    """List discovered profile names and directory IDs for Chrome, Brave, or Edge."""
    try:
        canonical = normalize_browser_name(browser)
    except ValueError as exc:
        return f"Error: {exc}"

    profiles = discover_browser_profiles(canonical)
    if not profiles:
        return f"No profiles found for {canonical} (checked {get_local_state_path(canonical)})."

    lines = [f"{canonical.title()} profiles ({len(profiles)}):"]
    for p in profiles:
        extra_bits = [b for b in (p.get("gaia_name"), p.get("user_name")) if b and b != p["name"]]
        extra = f" - {', '.join(extra_bits)}" if extra_bits else ""
        lines.append(f"- {p['name']} ({p['directory']}){extra}")
    return "\n".join(lines)


def open_in_browser(browser: str, url: str = "", profile: str = "") -> str:
    """Launch Chrome, Brave, or Edge natively with optional `--profile-directory` and URL."""
    try:
        canonical = normalize_browser_name(browser)
    except ValueError as exc:
        return f"Error: {exc}"

    executable = find_browser_executable(canonical)
    if executable is None:
        return f"Error: {canonical.title()} executable not found on this machine."

    resolved_profile: dict[str, str] | None = None
    if profile.strip():
        profiles = discover_browser_profiles(canonical)
        resolved_profile = resolve_profile_directory(canonical, profile, profiles=profiles)
        if resolved_profile is None:
            if profiles:
                available = ", ".join(f"{p['name']} ({p['directory']})" for p in profiles)
                return (
                    f"Error: Profile '{profile}' not found for {canonical}. "
                    f"Available profiles: {available}."
                )
            return f"Error: No profiles discovered for {canonical} to match '{profile}'."

    try:
        normalized_url = _normalize_optional_url(url)
    except ValueError as exc:
        return f"Error: {exc}"

    profile_dir = resolved_profile["directory"] if resolved_profile is not None else ""
    argv = build_browser_launch_args(
        executable,
        url=normalized_url,
        profile_directory=profile_dir,
    )
    subprocess.Popen(
        argv,
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    parts = [f"Opened {canonical}"]
    if resolved_profile is not None:
        parts.append(f"(profile: {resolved_profile['name']} [{resolved_profile['directory']}])")
    if normalized_url:
        parts.append(f"at {normalized_url}")
    return " ".join(parts) + "."
