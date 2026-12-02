"""Unit tests for Phase 9 Universal Windows 11 App Indexer & upgraded open_app."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vayu.tools import system
from vayu.tools.app_indexer import IndexedApp, WindowsAppIndex, _scan_start_apps, _scan_start_menu


def test_start_apps_and_start_menu_scanners_filter_noise_and_parse_json(tmp_path: Path) -> None:
    fake_ps_out = json.dumps(
        [
            {"Name": "WhatsApp", "AppID": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"},
            {"Name": "NitroSense", "AppID": "AcerIncorporated.NitroSenseV4_48frkmn4fz8za!App"},
            {"Name": "Uninstall Old Tool", "AppID": "Fake.Uninstall!App"},
        ]
    )
    calls: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append({"cmd": cmd, "kwargs": kwargs})
        return SimpleNamespace(returncode=0, stdout=fake_ps_out, stderr="")

    start_apps = _scan_start_apps(run_fn=fake_run)
    names = {a.name: a for a in start_apps}
    assert "WhatsApp" in names
    assert names["WhatsApp"].launch_kind == "aumid"
    assert names["WhatsApp"].target == "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"
    assert "NitroSense" in names
    assert "Uninstall Old Tool" not in names
    assert calls[0]["kwargs"].get("shell") is False
    assert "-WindowStyle" in calls[0]["cmd"] and "Hidden" in calls[0]["cmd"]

    # Start Menu .lnk scan excludes uninstallers and readme shortcuts
    menu_dir = tmp_path / "Programs"
    (menu_dir / "Games").mkdir(parents=True)
    (menu_dir / "Spotify.lnk").write_bytes(b"")
    (menu_dir / "Games" / "Steam.lnk").write_bytes(b"")
    (menu_dir / "Games" / "Uninstall Steam.lnk").write_bytes(b"")
    (menu_dir / "Readme.lnk").write_bytes(b"")

    lnk_apps = _scan_start_menu([menu_dir])
    lnk_names = {a.name for a in lnk_apps}
    assert lnk_names == {"Spotify", "Steam"}


def test_windows_app_index_ttl_cache_fuzzy_matching_and_launch_kinds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scan_count = {"start": 0}
    now = {"t": 100.0}

    def scan_uwp() -> list[IndexedApp]:
        scan_count["start"] += 1
        return [
            IndexedApp("WhatsApp", "whatsapp", "whatsapp", "aumid", "WhatsApp.AUMID!App", "start_apps"),
            IndexedApp("NitroSense", "nitrosense", "nitrosense", "aumid", "Acer.Nitro!App", "start_apps"),
        ]

    lnk_file = tmp_path / "Spotify.lnk"
    lnk_file.write_bytes(b"")

    def scan_menu() -> list[IndexedApp]:
        return [
            IndexedApp("Spotify", "spotify", "spotify", "lnk", str(lnk_file), "start_menu"),
        ]

    def scan_reg() -> list[IndexedApp]:
        return [
            IndexedApp(
                "Visual Studio Code",
                "visual studio code",
                "visualstudiocode",
                "exe",
                r"C:\Apps\Code.exe",
                "app_paths",
            )
        ]

    idx = WindowsAppIndex(
        cache_ttl_sec=300.0,
        scan_start_apps_fn=scan_uwp,
        scan_start_menu_fn=scan_menu,
        scan_registry_fn=scan_reg,
        time_fn=lambda: now["t"],
    )

    # Fuzzy + alias resolution hits cached index cleanly
    app_wa, _ = idx.resolve("whats app")
    assert app_wa is not None and app_wa.name == "WhatsApp"

    app_ns, _ = idx.resolve("NitroSene")
    assert app_ns is not None and app_ns.name == "NitroSense"

    app_code, _ = idx.resolve("vs code")
    assert app_code is not None and app_code.target == r"C:\Apps\Code.exe"
    assert scan_count["start"] == 1

    # Within 5-minute TTL -> no rescan; after 301s or explicit refresh -> rescans
    now["t"] = 250.0
    assert idx.is_cached is True
    idx.resolve("spotify")
    assert scan_count["start"] == 1
    now["t"] = 405.0
    assert idx.is_cached is False
    idx.resolve("spotify")
    assert scan_count["start"] == 2
    idx.refresh()
    assert scan_count["start"] == 3

    # Missing app returns top-3 closest suggestions
    missing, suggestions = idx.resolve("zzzunknownapp")
    assert missing is None
    assert len(suggestions) <= 3

    # Launch execution checks (AUMID -> explorer shell:AppsFolder, .lnk -> startfile, .exe -> Popen)
    popen_calls: list[tuple[list[str], dict[str, Any]]] = []
    startfile_calls: list[str] = []
    monkeypatch.setattr(
        system.subprocess,
        "Popen",
        lambda cmd, **kw: popen_calls.append((cmd, kw)),
    )
    monkeypatch.setattr(system.os, "startfile", lambda target: startfile_calls.append(target), raising=False)

    assert system.open_app("whats app", app_index=idx) == "Opened app: WhatsApp"
    assert popen_calls[-1][0] == ["explorer.exe", "shell:AppsFolder\\WhatsApp.AUMID!App"]
    assert popen_calls[-1][1].get("shell") is False

    assert system.open_app("Spotify", app_index=idx) == "Opened app: Spotify"
    assert startfile_calls[-1] == str(lnk_file)

    assert system.open_app("Visual Studio Code", app_index=idx) == "Opened app: Visual Studio Code"
    assert popen_calls[-1][0] == [r"C:\Apps\Code.exe"]

    missing_msg = system.open_app("WhatsFakeUnknown", app_index=idx)
    assert missing_msg.startswith("Blocked:")
    assert "WhatsApp" in missing_msg
