"""Native Windows browser profile discovery, creation, Guest mode, and launching."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from vayu.tools.desktop_control import (
    find_active_browser_window,
    open_url_in_existing_browser_tab,
)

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

_GUEST_ALIASES = frozenset({"guest", "guest mode", "guest profile"})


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
    """Parse Chromium `Local State` JSON (and `Profile */Preferences` fallback) into profile dicts."""
    path = local_state_path or get_local_state_path(browser)
    by_dir: dict[str, dict[str, str]] = {}

    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            info_cache = (data.get("profile") or {}).get("info_cache") or {}
            if isinstance(info_cache, dict):
                for directory, info in info_cache.items():
                    if not isinstance(info, dict):
                        continue
                    by_dir[str(directory)] = {
                        "directory": str(directory),
                        "name": str(info.get("name") or directory),
                        "gaia_name": str(info.get("gaia_name") or ""),
                        "user_name": str(info.get("user_name") or ""),
                    }
        except (OSError, json.JSONDecodeError):
            pass

    # Also detect newly created Profile N folders that contain Preferences before Chromium writes Local State
    user_data_dir = path.parent
    if user_data_dir.is_dir():
        try:
            for sub in user_data_dir.iterdir():
                if not sub.is_dir():
                    continue
                if sub.name != "Default" and not sub.name.startswith("Profile "):
                    continue
                if sub.name in by_dir:
                    continue
                prefs_file = sub / "Preferences"
                if prefs_file.is_file():
                    try:
                        prefs = json.loads(prefs_file.read_text(encoding="utf-8", errors="replace"))
                        prof_name = str(((prefs.get("profile") or {}).get("name")) or sub.name)
                    except (OSError, json.JSONDecodeError):
                        prof_name = sub.name
                    by_dir[sub.name] = {
                        "directory": sub.name,
                        "name": prof_name,
                        "gaia_name": "",
                        "user_name": "",
                    }
        except OSError:
            pass

    profiles = list(by_dir.values())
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

    for entry in candidates:
        for field in ("name", "gaia_name", "user_name", "directory"):
            if entry.get(field, "").strip().lower() == q:
                return entry

    for entry in candidates:
        for field in ("name", "gaia_name", "user_name", "directory"):
            val = entry.get(field, "").strip().lower()
            if val.startswith(q):
                return entry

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
    guest: bool = False,
) -> list[str]:
    """Construct safe `subprocess.Popen` argv list with `--guest` or `--profile-directory` and URL."""
    argv = [executable]
    if guest:
        argv.append("--guest")
    elif profile_directory:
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
    """Open URL in existing window of `browser`, or launch Chrome/Brave/Edge with optional profile."""
    try:
        canonical = normalize_browser_name(browser)
    except ValueError as exc:
        return f"Error: {exc}"

    try:
        normalized_url = _normalize_optional_url(url)
    except ValueError as exc:
        return f"Error: {exc}"

    cleaned_profile = " ".join(profile.strip().split())
    if normalized_url and not cleaned_profile:
        active = find_active_browser_window(canonical)
        if active is not None:
            hwnd, _title, _name = active
            if open_url_in_existing_browser_tab(hwnd, normalized_url):
                return f"Opened tab in existing {canonical} window at {normalized_url}."

    executable = find_browser_executable(canonical)
    if executable is None:
        return f"Error: {canonical.title()} executable not found on this machine."
    if cleaned_profile.lower() in _GUEST_ALIASES:
        argv = build_browser_launch_args(executable, url=normalized_url, guest=True)
        subprocess.Popen(
            argv,
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        msg = f"Opened {canonical} in Guest mode"
        if normalized_url:
            msg += f" at {normalized_url}"
        return msg + "."

    resolved_profile: dict[str, str] | None = None
    if cleaned_profile:
        profiles = discover_browser_profiles(canonical)
        resolved_profile = resolve_profile_directory(canonical, cleaned_profile, profiles=profiles)
        if resolved_profile is None:
            if profiles:
                available = ", ".join(f"{p['name']} ({p['directory']})" for p in profiles)
                return (
                    f"Error: Profile '{profile}' not found for {canonical}. "
                    f"Available profiles: {available}."
                )
            return f"Error: No profiles discovered for {canonical} to match '{profile}'."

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


def create_browser_profile(
    browser: str,
    profile_name: str,
    open_now: bool = True,
) -> str:
    """Create a new persistent profile directory (`Profile N`) for Chrome, Brave, or Edge."""
    try:
        canonical = normalize_browser_name(browser)
    except ValueError as exc:
        return f"Error: {exc}"

    cleaned_name = " ".join(profile_name.strip().split())
    if not cleaned_name:
        return "Error: profile_name cannot be empty."

    if cleaned_name.lower() in _GUEST_ALIASES:
        if open_now:
            launch_msg = open_in_browser(canonical, profile="guest")
            return f"Guest mode is built into {canonical.title()}. {launch_msg}"
        return f"Guest mode is built into {canonical.title()}; use profile='guest' to launch it."

    local_state_path = get_local_state_path(canonical)
    user_data_dir = local_state_path.parent
    existing = discover_browser_profiles(canonical, local_state_path=local_state_path)

    for entry in existing:
        if entry["name"].strip().lower() == cleaned_name.lower():
            if open_now:
                launch_msg = open_in_browser(canonical, profile=entry["directory"])
                return f"Profile '{entry['name']}' already exists ({entry['directory']}). {launch_msg}"
            return f"Profile '{entry['name']}' already exists at {entry['directory']}."

    used_dirs = {entry["directory"] for entry in existing}
    if user_data_dir.is_dir():
        for sub in user_data_dir.iterdir():
            if sub.is_dir():
                used_dirs.add(sub.name)

    next_num = 1
    while f"Profile {next_num}" in used_dirs:
        next_num += 1
    next_dir = f"Profile {next_num}"

    profile_folder = user_data_dir / next_dir
    profile_folder.mkdir(parents=True, exist_ok=True)
    prefs_path = profile_folder / "Preferences"
    prefs_payload = {"profile": {"name": cleaned_name}}
    prefs_path.write_text(json.dumps(prefs_payload, indent=2), encoding="utf-8")

    if open_now:
        executable = find_browser_executable(canonical)
        if executable is None:
            return (
                f"Created {canonical} profile '{cleaned_name}' ({next_dir}), "
                f"but {canonical.title()} executable was not found to launch."
            )
        argv = build_browser_launch_args(executable, profile_directory=next_dir)
        subprocess.Popen(
            argv,
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return f"Created and opened {canonical} profile '{cleaned_name}' ({next_dir})."

    return f"Created {canonical} profile '{cleaned_name}' ({next_dir})."
