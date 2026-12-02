"""Unit tests for all 12 Phase 9 native Windows 11 system_toggle controls, safety, & Fast-Path."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from vayu.core.agent import _SIDE_EFFECT_TOOLS, VayuAgent
from vayu.core.brain import VayuBrain
from vayu.core.fast_path import FastPathRouter
from vayu.core.prompts import build_system_prompt
from vayu.tools import system_toggles
from vayu.tools.builtin import build_default_registry
from vayu.tools.registry import ToolRegistry
from vayu.tools.safety import requires_tool_confirmation


def test_all_12_system_toggles_core_behaviors(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. hotspot -> delegates to toggle_mobile_hotspot cleanly
    monkeypatch.setattr(
        system_toggles,
        "toggle_mobile_hotspot",
        lambda action: f"Mobile Hotspot is {action.upper()} (SSID: VayuNet | Password: 12345678).",
    )
    assert "ON" in system_toggles.system_toggle("hotspot", "on")

    # 2 & 3. wifi + bluetooth via WinRT Radio PowerShell mock
    ps_calls: list[list[str]] = []

    def fake_ps_radio(cmd: list[str], **_kw: Any) -> SimpleNamespace:
        ps_calls.append(cmd)
        script = cmd[-1]
        kind = "WiFi" if "targetKind = 'WiFi'" in script else "Bluetooth"
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"ok": True, "kind": kind, "state": "Off", "access": "Allowed"}),
            stderr="",
        )

    assert "OFF" in system_toggles._toggle_radio("WiFi", "off", run_fn=fake_ps_radio)
    assert "OFF" in system_toggles._toggle_radio("Bluetooth", "off", run_fn=fake_ps_radio)
    assert len(ps_calls) == 2

    # 4. night_light CloudStore REG_BINARY payload transforms cleanly
    sample_off = bytearray(41)
    sample_off[10:15] = bytes([0x80, 0xC1, 0x84, 0xD5, 0x06])
    sample_off[18] = 0x13
    sample_off[19:25] = bytes([0x43, 0x42, 0x01, 0x00, 0xD0, 0x0A])
    stored = {"data": bytes(sample_off)}

    on_msg = system_toggles._toggle_night_light(
        "on",
        read_data_fn=lambda: stored["data"],
        write_data_fn=lambda payload: stored.__setitem__("data", payload),
    )
    assert "ON" in on_msg
    assert len(stored["data"]) == 43
    assert stored["data"][18] == 0x15
    assert stored["data"][23:25] == b"\x10\x00"

    off_msg = system_toggles._toggle_night_light(
        "off",
        read_data_fn=lambda: stored["data"],
        write_data_fn=lambda payload: stored.__setitem__("data", payload),
    )
    assert "OFF" in off_msg
    assert len(stored["data"]) == 41
    assert stored["data"][18] == 0x13

    # 5. brightness WMI mock
    def fake_ps_bright(_cmd: list[str], **_kw: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "brightness": 50}), stderr="")

    assert "50%" in system_toggles._toggle_brightness("set", 50, run_fn=fake_ps_bright)

    # 6. volume COM + fallback APPCOMMAND
    assert "75%" in system_toggles._toggle_volume(
        "set",
        75,
        audio_fn=lambda _flow, _act, val: {"ok": True, "level": val or 75, "muted": False},
    )
    sent_cmds: list[int] = []
    assert "Sent Windows volume mute" in system_toggles._toggle_volume(
        "mute",
        None,
        audio_fn=lambda *_a: {"ok": False, "error": "no endpoint"},
        appcommand_fn=lambda code: sent_cmds.append(code) or True,
    )
    assert sent_cmds == [system_toggles._APPCOMMAND_VOLUME_MUTE]

    # 7. mic_mute COM + fallback
    assert "MUTED" in system_toggles._toggle_mic_mute(
        "mute",
        audio_fn=lambda _flow, _act, _val: {"ok": True, "level": 100, "muted": True},
    )

    # 8. dark_mode registry mock
    theme_val = {"light": 1}
    dark_msg = system_toggles._toggle_dark_mode(
        "dark",
        read_theme_fn=lambda: theme_val["light"],
        write_theme_fn=lambda v: theme_val.__setitem__("light", v),
    )
    assert "Dark" in dark_msg and theme_val["light"] == 0

    # 9. keep_awake execution state toggle + reset
    system_toggles.reset_keep_awake()
    exec_flags: list[int] = []
    assert "ON" in system_toggles._toggle_keep_awake("on", exec_state_fn=lambda f: exec_flags.append(f) or 1)
    assert exec_flags[-1] & system_toggles._ES_DISPLAY_REQUIRED
    assert "OFF" in system_toggles._toggle_keep_awake("off", exec_state_fn=lambda f: exec_flags.append(f) or 1)
    assert exec_flags[-1] == system_toggles._ES_CONTINUOUS

    # 10. desktop_icons
    assert "HIDDEN" in system_toggles._toggle_desktop_icons(
        "hide", icons_op_fn=lambda _a: {"ok": True, "visible": False}
    )

    # 11. pin_window
    assert "PINNED" in system_toggles._toggle_pin_window(
        "on",
        target_window_fn=lambda: (1234, "Notepad"),
        pin_hwnd_fn=lambda hwnd, act: {"ok": hwnd == 1234 and act == "on", "pinned": True},
    )

    # 12. power (lock / screen_off / sleep)
    assert "Locked" in system_toggles._trigger_power("lock", lock_fn=lambda: True)
    assert "monitor" in system_toggles._trigger_power("screen_off", screen_off_fn=lambda: True)
    assert "Sleep" in system_toggles._trigger_power("sleep", sleep_fn=lambda: True)


def test_power_sleep_requires_confirmation_even_via_fast_path(monkeypatch: pytest.MonkeyPatch) -> None:
    assert requires_tool_confirmation("system_toggle", {"target": "power", "action": "sleep"}) is True
    assert requires_tool_confirmation("system_toggle", {"target": "wifi", "action": "off"}) is False

    executed: list[tuple[str, dict[str, Any]]] = []
    registry = ToolRegistry()
    registry.register(
        name="system_toggle",
        description="Unified toggle",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda **kw: executed.append(("system_toggle", kw)) or "Slept",
    )

    class _DummyBrain:
        settings = SimpleNamespace(MEMORY_MAX_PINNED_FACTS=0, MEMORY_MAX_INJECT_CHARS=0)

        def add_message(self, _m: Any) -> None:
            pass

    agent = VayuAgent(brain=_DummyBrain(), registry=registry, fast_path=FastPathRouter())  # type: ignore[arg-type]

    # Cancel confirmation -> sleep must NOT execute!
    events_cancel = list(agent.run_turn("sleep pc", confirm_callback=lambda *_a: False))
    assert executed == []
    assert any(ev.type == "content" and "cancelled" in ev.text.lower() for ev in events_cancel)

    # Accept confirmation -> executes cleanly
    confirm_seen: list[str] = []
    list(agent.run_turn("sleep pc", confirm_callback=lambda n, _a: confirm_seen.append(n) or True))
    assert confirm_seen == ["system_toggle"]
    assert executed == [("system_toggle", {"target": "power", "action": "sleep"})]


@pytest.mark.parametrize(
    ("phrase", "expected_target", "expected_action", "expected_value"),
    [
        ("hotspot kholo", "hotspot", "on", None),
        ("mere laptop ka hotspot kholo", "hotspot", "on", None),
        ("hotspot band karo", "hotspot", "off", None),
        ("hotspot status", "hotspot", "status", None),
        ("wifi off", "wifi", "off", None),
        ("wifi on", "wifi", "on", None),
        ("bluetooth on", "bluetooth", "on", None),
        ("bluetooth off", "bluetooth", "off", None),
        ("night light on", "night_light", "on", None),
        ("night light off", "night_light", "off", None),
        ("brightness 50", "brightness", "set", 50),
        ("brightness up", "brightness", "up", None),
        ("mute audio", "volume", "mute", None),
        ("volume 40", "volume", "set", 40),
        ("mute mic", "mic_mute", "mute", None),
        ("unmute mic", "mic_mute", "unmute", None),
        ("dark mode on", "dark_mode", "dark", None),
        ("light mode", "dark_mode", "light", None),
        ("keep awake on", "keep_awake", "on", None),
        ("hide desktop icons", "desktop_icons", "hide", None),
        ("pin this window", "pin_window", "on", None),
        ("lock pc", "power", "lock", None),
        ("turn off screen", "power", "screen_off", None),
        ("sleep pc", "power", "sleep", None),
    ],
)
def test_fast_path_routes_all_12_system_toggles(
    phrase: str,
    expected_target: str,
    expected_action: str,
    expected_value: int | None,
) -> None:
    router = FastPathRouter()
    match = router.match(phrase)
    assert match is not None, f"Expected Fast-Path match for {phrase!r}"
    assert match.tool_name == "system_toggle"
    assert match.arguments["target"] == expected_target
    assert match.arguments["action"] == expected_action
    assert match.arguments.get("value") == expected_value


def test_system_toggle_registered_side_effect_and_prompt() -> None:
    reg = build_default_registry()
    assert "system_toggle" in reg
    assert "system_toggle" in _SIDE_EFFECT_TOOLS
    prompt = build_system_prompt()
    assert "system_toggle" in prompt
