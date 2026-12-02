"""Universal Windows 11 application indexer (UWP StartApps, Start Menu .lnk, Registry App Paths)."""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore[assignment]

_CACHE_TTL_SEC = 300.0
_EXCLUDED_SHORTCUT_RE = re.compile(
    r"\b(?:uninstall\w*|unins\d*|readme|release\s+notes|change\s*log)\b",
    re.IGNORECASE,
)
_EXCLUDED_EXACT_STEMS = frozenset({"help", "manual", "license", "website", "documentation"})
_NOISE_SUFFIX_RE = re.compile(r"(?:\.(?:exe|lnk)|\s+(?:app|application))$", re.IGNORECASE)

APP_NAME_ALIASES: dict[str, tuple[str, ...]] = {
    "vs code": ("visual studio code", "code"),
    "vscode": ("visual studio code", "code"),
    "code": ("visual studio code", "code"),
    "calc": ("calculator",),
    "calculator": ("calculator",),
    "settings": ("settings",),
    "windows settings": ("settings",),
    "whats app": ("whatsapp",),
    "whatsapp": ("whatsapp",),
    "whatsapp desktop": ("whatsapp",),
    "wp": ("whatsapp",),
    "nitro sense": ("nitrosense", "acer nitrosense"),
    "nitrosense": ("nitrosense", "acer nitrosense"),
    "edge": ("microsoft edge", "msedge"),
    "msedge": ("microsoft edge", "msedge"),
    "chrome": ("google chrome", "chrome"),
    "google chrome": ("google chrome", "chrome"),
    "brave": ("brave", "brave browser"),
    "terminal": ("terminal", "windows terminal"),
    "wt": ("terminal", "windows terminal"),
    "powershell": ("windows powershell", "powershell"),
    "notepad": ("notepad",),
    "paint": ("paint", "mspaint"),
    "mspaint": ("paint", "mspaint"),
    "task manager": ("task manager", "taskmgr"),
    "taskmgr": ("task manager", "taskmgr"),
    "explorer": ("file explorer", "explorer"),
    "file explorer": ("file explorer", "explorer"),
}


@dataclass(frozen=True)
class IndexedApp:
    """Single indexed Windows 11 application launch target."""

    name: str
    norm_name: str
    spaceless_name: str
    launch_kind: Literal["aumid", "lnk", "exe"]
    target: str
    source: Literal["start_apps", "start_menu", "app_paths"]


def normalize_app_query(text: str) -> str:
    """Normalize an application name for exact, token, alias, and fuzzy lookup."""
    cleaned = _NOISE_SUFFIX_RE.sub("", " ".join((text or "").strip().split()))
    cleaned = re.sub(r"[^\w]+", " ", cleaned.lower()).strip()
    cleaned = _NOISE_SUFFIX_RE.sub("", cleaned).strip()
    return " ".join(cleaned.split())


def _is_excluded_shortcut_name(stem: str) -> bool:
    norm = normalize_app_query(stem)
    if not norm or norm in _EXCLUDED_EXACT_STEMS:
        return True
    return bool(_EXCLUDED_SHORTCUT_RE.search(stem))


def _parse_json_output(raw: str) -> Any:
    text = (raw or "").strip()
    if not text:
        return []
    for idx, ch in enumerate(text):
        if ch in "[{":
            try:
                return json.loads(text[idx:])
            except json.JSONDecodeError:
                continue
    return []


def _scan_start_apps(run_fn: Callable[..., Any] | None = None) -> list[IndexedApp]:
    runner = run_fn or subprocess.run
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-Command",
        "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress",
    ]
    try:
        proc = runner(
            cmd,
            capture_output=True,
            text=True,
            timeout=8,
            shell=False,
            creationflags=creationflags,
        )
    except Exception:
        return []

    data = _parse_json_output(getattr(proc, "stdout", ""))
    items = [data] if isinstance(data, dict) else (data if isinstance(data, list) else [])
    results: list[IndexedApp] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "").strip()
        aumid = str(item.get("AppID") or "").strip()
        if not name or not aumid or _is_excluded_shortcut_name(name):
            continue
        norm = normalize_app_query(name)
        if not norm:
            continue
        results.append(
            IndexedApp(
                name=name,
                norm_name=norm,
                spaceless_name=norm.replace(" ", ""),
                launch_kind="aumid",
                target=aumid,
                source="start_apps",
            )
        )
    return results


def _default_start_menu_dirs() -> list[Path]:
    dirs: list[Path] = []
    prog_data = os.environ.get("ProgramData") or os.environ.get("ALLUSERSPROFILE")
    app_data = os.environ.get("APPDATA")
    if prog_data:
        dirs.append(Path(prog_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    if app_data:
        dirs.append(Path(app_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return dirs


def _scan_start_menu(roots: list[Path] | None = None) -> list[IndexedApp]:
    results: list[IndexedApp] = []
    for root in (roots if roots is not None else _default_start_menu_dirs()):
        if not root.is_dir():
            continue
        try:
            for lnk in root.rglob("*.lnk"):
                stem = lnk.stem.strip()
                if not stem or _is_excluded_shortcut_name(stem):
                    continue
                norm = normalize_app_query(stem)
                if not norm:
                    continue
                results.append(
                    IndexedApp(
                        name=stem,
                        norm_name=norm,
                        spaceless_name=norm.replace(" ", ""),
                        launch_kind="lnk",
                        target=str(lnk),
                        source="start_menu",
                    )
                )
        except OSError:
            continue
    return results


def _scan_registry_app_paths() -> list[IndexedApp]:
    if sys.platform != "win32" or winreg is None:
        return []

    subkey_root = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    results: list[IndexedApp] = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey_root, 0, winreg.KEY_READ) as root_key:
                idx = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(root_key, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root_key, sub_name, 0, winreg.KEY_READ) as app_key:
                            val, _typ = winreg.QueryValueEx(app_key, "")
                    except OSError:
                        continue
                    exe_path = os.path.expandvars(str(val or "").strip().strip('"'))
                    if not exe_path:
                        continue
                    if os.path.sep in exe_path and not Path(exe_path).is_file():
                        continue
                    display = Path(sub_name).stem.strip()
                    norm = normalize_app_query(display)
                    if not norm:
                        continue
                    results.append(
                        IndexedApp(
                            name=display,
                            norm_name=norm,
                            spaceless_name=norm.replace(" ", ""),
                            launch_kind="exe",
                            target=exe_path,
                            source="app_paths",
                        )
                    )
        except OSError:
            continue
    return results


class WindowsAppIndex:
    """5-minute TTL cached index of installed UWP, Start Menu, and Registry Windows apps."""

    def __init__(
        self,
        *,
        cache_ttl_sec: float = _CACHE_TTL_SEC,
        scan_start_apps_fn: Callable[[], list[IndexedApp]] | None = None,
        scan_start_menu_fn: Callable[[], list[IndexedApp]] | None = None,
        scan_registry_fn: Callable[[], list[IndexedApp]] | None = None,
        time_fn: Callable[[], float] | None = None,
    ) -> None:
        self._ttl_sec = max(0.0, float(cache_ttl_sec))
        self._scan_start_apps = scan_start_apps_fn or _scan_start_apps
        self._scan_start_menu = scan_start_menu_fn or _scan_start_menu
        self._scan_registry = scan_registry_fn or _scan_registry_app_paths
        self._time = time_fn or time.monotonic
        self._lock = threading.Lock()
        self._apps: list[IndexedApp] = []
        self._last_refresh: float | None = None

    @property
    def is_cached(self) -> bool:
        with self._lock:
            if self._last_refresh is None:
                return False
            return (self._time() - self._last_refresh) < self._ttl_sec

    def _dedupe_apps(self, items: list[IndexedApp]) -> list[IndexedApp]:
        # Prefer exe / start_menu / aumid deterministically when identical normalized name collides,
        # while retaining distinct launch targets if helpful.
        rank = {"exe": 0, "lnk": 1, "aumid": 2}
        by_norm: dict[str, IndexedApp] = {}
        for app in sorted(items, key=lambda a: (rank.get(a.launch_kind, 9), len(a.name))):
            if app.norm_name not in by_norm:
                by_norm[app.norm_name] = app
        return list(by_norm.values())

    def refresh(self) -> list[IndexedApp]:
        """Synchronously rebuild the installed Windows app cache."""
        collected: list[IndexedApp] = []
        collected.extend(self._scan_start_apps())
        collected.extend(self._scan_start_menu())
        collected.extend(self._scan_registry())
        deduped = self._dedupe_apps(collected)
        with self._lock:
            self._apps = deduped
            self._last_refresh = self._time()
        return list(deduped)

    def get_apps(self, *, force_refresh: bool = False) -> list[IndexedApp]:
        """Return cached applications, scanning if stale or uninitialized."""
        if not force_refresh:
            with self._lock:
                if (
                    self._last_refresh is not None
                    and (self._time() - self._last_refresh) < self._ttl_sec
                ):
                    return list(self._apps)
        return self.refresh()

    def _closest_names(self, norm_query: str, apps: list[IndexedApp], *, limit: int = 3) -> list[str]:
        if not norm_query or not apps:
            return [a.name for a in apps[:limit]]
        names_by_norm = {a.norm_name: a.name for a in apps}
        suggestions = difflib.get_close_matches(
            norm_query,
            list(names_by_norm.keys()),
            n=limit,
            cutoff=0.4,
        )
        seen: list[str] = [names_by_norm[s] for s in suggestions if s in names_by_norm]
        tokens = [t for t in norm_query.split() if t]
        for app in apps:
            if len(seen) >= limit:
                break
            if app.name not in seen and any(tok in app.norm_name for tok in tokens):
                seen.append(app.name)
        return seen[:limit]

    def resolve(
        self,
        query: str,
        *,
        force_refresh: bool = False,
    ) -> tuple[IndexedApp | None, list[str]]:
        """Resolve an app name cleanly via exact -> alias -> token/prefix -> difflib fuzzy match."""
        norm = normalize_app_query(query)
        if not norm:
            return None, []
        spaceless = norm.replace(" ", "")
        apps = self.get_apps(force_refresh=force_refresh)
        if not apps:
            return None, []

        # 1. Exact normalized or spaceless match
        for app in apps:
            if app.norm_name == norm or app.spaceless_name == spaceless:
                return app, []

        # 2. Alias map lookup
        alias_targets = APP_NAME_ALIASES.get(norm, ())
        for target_norm in alias_targets:
            target_sl = target_norm.replace(" ", "")
            for app in apps:
                if app.norm_name == target_norm or app.spaceless_name == target_sl:
                    return app, []

        # 3. Prefix match, then all-token containment (shortest app name wins)
        prefix_hits = [
            a
            for a in apps
            if a.norm_name.startswith(norm) or a.spaceless_name.startswith(spaceless)
        ]
        if prefix_hits:
            best = min(prefix_hits, key=lambda a: (len(a.norm_name), a.name))
            return best, []

        q_tokens = norm.split()
        if q_tokens:
            token_hits = [
                a
                for a in apps
                if all(tok in a.norm_name.split() for tok in q_tokens)
            ]
            if token_hits:
                best = min(token_hits, key=lambda a: (len(a.norm_name), a.name))
                return best, []

        # 4. difflib close matches (cutoff=0.65)
        norm_map = {a.norm_name: a for a in apps}
        close_norms = difflib.get_close_matches(norm, list(norm_map.keys()), n=1, cutoff=0.65)
        if close_norms:
            return norm_map[close_norms[0]], []

        sl_map = {a.spaceless_name: a for a in apps}
        close_sl = difflib.get_close_matches(spaceless, list(sl_map.keys()), n=1, cutoff=0.65)
        if close_sl:
            return sl_map[close_sl[0]], []

        return None, self._closest_names(norm, apps, limit=3)


_DEFAULT_APP_INDEX_LOCK = threading.Lock()
_DEFAULT_APP_INDEX: WindowsAppIndex | None = None


def get_default_app_index() -> WindowsAppIndex:
    """Return the process-wide lazy 5-minute TTL `WindowsAppIndex`."""
    global _DEFAULT_APP_INDEX
    with _DEFAULT_APP_INDEX_LOCK:
        if _DEFAULT_APP_INDEX is None:
            _DEFAULT_APP_INDEX = WindowsAppIndex()
        return _DEFAULT_APP_INDEX


def refresh_app_index() -> list[IndexedApp]:
    """Force-refresh the default installed Windows application cache."""
    return get_default_app_index().refresh()
