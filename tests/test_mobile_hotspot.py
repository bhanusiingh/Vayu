"""Unit tests for Phase 8.8 native Windows 11 Mobile Hotspot tool & Fast-Path routing."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from vayu.core.agent import _SIDE_EFFECT_TOOLS
from vayu.core.fast_path import FastPathRouter
from vayu.core.prompts import build_system_prompt
from vayu.tools.builtin import build_default_registry
from vayu.tools.system import toggle_mobile_hotspot


def _mock_ps_runner(
    captured_calls: list[dict[str, Any]],
    payload: dict[str, Any],
    *,
    returncode: int = 0,
    stderr: str = "",
):
    def _runner(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        captured_calls.append({"cmd": cmd, "kwargs": kwargs})
        return SimpleNamespace(
            returncode=returncode,
            stdout=json.dumps(payload),
            stderr=stderr,
        )

    return _runner


def test_toggle_mobile_hotspot_on_off_status_winrt_hidden_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        subprocess,
        "run",
        _mock_ps_runner(
            calls,
            {
                "ok": True,
                "status": "Success",
                "state": "On",
                "ssid": "VayuNet",
                "passphrase": "SecretPass99",
                "error": "",
            },
        ),
    )

    res_on = toggle_mobile_hotspot("on")
    assert "ON" in res_on
    assert "VayuNet" in res_on
    assert "SecretPass99" in res_on

    assert len(calls) == 1
    cmd = calls[0]["cmd"]
    kwargs = calls[0]["kwargs"]
    assert cmd[0] == "powershell.exe"
    assert "-NoProfile" in cmd
    assert "-NonInteractive" in cmd
    assert "-WindowStyle" in cmd and "Hidden" in cmd
    assert "NetworkOperatorTetheringManager" in cmd[-1]
    assert "netsh" not in cmd[-1].lower()
    assert kwargs.get("shell") is False
    assert kwargs.get("timeout") == 15
    assert kwargs.get("creationflags") == getattr(subprocess, "CREATE_NO_WINDOW", 0)

    monkeypatch.setattr(
        subprocess,
        "run",
        _mock_ps_runner(
            calls,
            {
                "ok": True,
                "status": "Success",
                "state": "Off",
                "ssid": "VayuNet",
                "passphrase": "SecretPass99",
                "error": "",
            },
        ),
    )
    res_off = toggle_mobile_hotspot("off")
    assert "OFF" in res_off
    assert "VayuNet" in res_off

    monkeypatch.setattr(
        subprocess,
        "run",
        _mock_ps_runner(
            calls,
            {
                "ok": True,
                "status": "StatusQuery",
                "state": "On",
                "ssid": "VayuNet",
                "passphrase": "SecretPass99",
                "error": "",
            },
        ),
    )
    res_status = toggle_mobile_hotspot("status")
    assert "On" in res_status
    assert "VayuNet" in res_status
    assert "SecretPass99" in res_status


def test_toggle_mobile_hotspot_handles_no_internet_and_failed_status_honestly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        subprocess,
        "run",
        _mock_ps_runner(
            calls,
            {
                "ok": False,
                "status": "NoInternetProfile",
                "state": "Off",
                "ssid": "",
                "passphrase": "",
                "error": "No active internet connection profile found.",
            },
        ),
    )
    err_no_net = toggle_mobile_hotspot("on")
    assert err_no_net.startswith("Error:")
    assert "No active internet" in err_no_net
    assert "Hotspot is ON" not in err_no_net

    monkeypatch.setattr(
        subprocess,
        "run",
        _mock_ps_runner(
            calls,
            {
                "ok": True,
                "status": "OperationInProgress",
                "state": "Off",
                "ssid": "VayuNet",
                "passphrase": "Secret",
                "error": "Tethering busy",
            },
        ),
    )
    err_failed = toggle_mobile_hotspot("on")
    assert err_failed.startswith("Error:")
    assert "OperationInProgress" in err_failed
    assert "Hotspot is ON" not in err_failed

    bad_action = toggle_mobile_hotspot("restart")
    assert bad_action.startswith("Error:")


def test_mobile_hotspot_registered_side_effect_prompt_and_fast_path() -> None:
    registry = build_default_registry()
    assert "system_toggle" in registry
    assert "system_toggle" in {t["function"]["name"] for t in registry.to_ollama_tools()}
    assert "system_toggle" in _SIDE_EFFECT_TOOLS

    prompt = build_system_prompt()
    assert "system_toggle" in prompt
    assert "netsh wlan set hostednetwork" in prompt

    router = FastPathRouter()
    on_phrases = [
        "turn on hotspot",
        "enable hotspot",
        "open hotspot",
        "hotspot on",
        "hotspot chalu karo",
        "hotspot kholo",
        "mere laptop ka hotspot kholo",
    ]
    for phrase in on_phrases:
        match = router.match(phrase)
        assert match is not None, f"Expected hotspot ON match for: {phrase}"
        assert match.tool_name == "system_toggle"
        assert match.arguments == {"target": "hotspot", "action": "on"}

    off_phrases = [
        "turn off hotspot",
        "disable hotspot",
        "close hotspot",
        "hotspot off",
        "hotspot band karo",
    ]
    for phrase in off_phrases:
        match = router.match(phrase)
        assert match is not None, f"Expected hotspot OFF match for: {phrase}"
        assert match.tool_name == "system_toggle"
        assert match.arguments == {"target": "hotspot", "action": "off"}

    status_phrases = [
        "hotspot status",
        "hotspot password",
        "hotspot ssid",
    ]
    for phrase in status_phrases:
        match = router.match(phrase)
        assert match is not None, f"Expected hotspot STATUS match for: {phrase}"
        assert match.tool_name == "system_toggle"
        assert match.arguments == {"target": "hotspot", "action": "status"}
