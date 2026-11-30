"""Unit tests for `vayu.tools.browser_profiles` (Local State parsing, fuzzy matching, launch args)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vayu.tools import browser_profiles


@pytest.fixture()
def mock_chrome_local_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    local_app_data = tmp_path / "AppData" / "Local"
    local_state = local_app_data / "Google" / "Chrome" / "User Data" / "Local State"
    local_state.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "profile": {
            "info_cache": {
                "Default": {
                    "name": "Bhanu",
                    "gaia_name": "Bhanu Singh",
                    "user_name": "bhanu@example.com",
                },
                "Profile 1": {
                    "name": "Shivangini",
                    "gaia_name": "Shivangini",
                    "user_name": "shivangini@example.com",
                },
                "Profile 2": {
                    "name": "ZenStreet",
                    "gaia_name": "ZenStreet Work",
                    "user_name": "work@zenstreet.ai",
                },
            }
        }
    }
    local_state.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    return local_state


def test_discover_browser_profiles_parses_local_state(mock_chrome_local_state: Path) -> None:
    profiles = browser_profiles.discover_browser_profiles("chrome")
    assert [p["directory"] for p in profiles] == ["Default", "Profile 1", "Profile 2"]
    assert [p["name"] for p in profiles] == ["Bhanu", "Shivangini", "ZenStreet"]
    assert profiles[0]["gaia_name"] == "Bhanu Singh"


def test_resolve_profile_directory_fuzzy_matches(mock_chrome_local_state: Path) -> None:
    assert browser_profiles.resolve_profile_directory("chrome", "bhanu")["directory"] == "Default"
    assert browser_profiles.resolve_profile_directory("chrome", "Bhanu Singh")["directory"] == "Default"
    assert browser_profiles.resolve_profile_directory("chrome", "zenstreet")["directory"] == "Profile 2"
    assert browser_profiles.resolve_profile_directory("chrome", "Profile 1")["directory"] == "Profile 1"
    assert browser_profiles.resolve_profile_directory("chrome", "Shivangini profile")["directory"] == "Profile 1"
    assert browser_profiles.resolve_profile_directory("chrome", "nonexistent") is None


def test_open_in_browser_builds_exact_profile_directory_and_url_args(
    mock_chrome_local_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched: list[tuple[list[str], dict]] = []
    monkeypatch.setattr(
        browser_profiles,
        "find_browser_executable",
        lambda b: f"C:\\Mock\\{b}.exe",
    )
    monkeypatch.setattr(
        browser_profiles.subprocess,
        "Popen",
        lambda argv, **kwargs: launched.append((argv, kwargs)),
    )

    msg = browser_profiles.open_in_browser("chrome", url="youtube", profile="bhanu")
    assert "Default" in msg
    assert "https://www.youtube.com" in msg
    assert launched == [
        (
            [
                "C:\\Mock\\chrome.exe",
                "--profile-directory=Default",
                "https://www.youtube.com",
            ],
            {
                "shell": False,
                "stdout": browser_profiles.subprocess.DEVNULL,
                "stderr": browser_profiles.subprocess.DEVNULL,
            },
        )
    ]


def test_open_in_browser_reports_actual_available_profiles_when_missing(
    mock_chrome_local_state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(browser_profiles, "find_browser_executable", lambda b: f"C:\\Mock\\{b}.exe")
    popen_mock = []
    monkeypatch.setattr(
        browser_profiles.subprocess,
        "Popen",
        lambda *a, **kw: popen_mock.append(a),
    )

    err = browser_profiles.open_in_browser("chrome", profile="UnknownUser")
    assert err.startswith("Error:")
    assert "Bhanu (Default)" in err
    assert "Shivangini (Profile 1)" in err
    assert "ZenStreet (Profile 2)" in err
    assert popen_mock == []


def test_list_browser_profiles_handles_missing_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    msg = browser_profiles.list_browser_profiles("brave")
    assert "No profiles found for brave" in msg
