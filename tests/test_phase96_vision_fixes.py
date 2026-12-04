"""Phase 9.6 tests: F9 zero-tool lock, negation routing, fresh vision turns, active-turn images, and chrome-filtered target scanning."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from vayu.config import Settings
from vayu.core.agent import VayuAgent, _classify_vision_scope
from vayu.core.brain import VayuBrain, _strip_historical_images
from vayu.core.types import Message
from vayu.tools import build_default_registry
from vayu.tools.screen_grounding import scan_screen_targets
from vayu.vision.capture import CapturedImage
from vayu.vision.router import VisionRouter


def _fake_capture(_source: str = "screen") -> CapturedImage:
    return CapturedImage(
        source="screen",
        label="Monitor 1 (1280x720)",
        width=1280,
        height=720,
        base64_jpeg="RkFLRV9KUEVH",
        capture_ms=12.0,
        size_kb=24.0,
    )


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        MEMORY_ENABLED=False,
        MEMORY_DB_PATH=str(tmp_path / "mem.db"),
        DEFAULT_THINK=False,
        HUD_SILENT_STEALTH=True,
    )


def test_negated_verbs_classify_readonly_and_skip_click_grid() -> None:
    router = VisionRouter()
    for prompt in (
        "Read what is on my screen. Do not click or open anything.",
        "Explain the question on screen without clicking or selecting options.",
        "Never press or open any button, just tell me the answer.",
        "Don't type or click anything on screen.",
    ):
        assert _classify_vision_scope(prompt) == "readonly"
        assert router.needs_click_grid(prompt) is False

    assert _classify_vision_scope("Read the question and click option B") == "screen_action"
    assert router.needs_click_grid("Read the question and click option B") is True


def test_f9_locks_zero_tools_bans_read_active_textbox_and_isolates_fresh_turn(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    reg = build_default_registry(cfg)
    recorded_calls: list[dict[str, Any]] = []

    def _fake_chat(**kwargs: Any):
        recorded_calls.append(kwargs)
        yield {"message": {"content": "Option B is correct."}, "done": False}
        yield {"message": {"content": ""}, "done": True, "eval_count": 6}

    client = MagicMock()
    client.chat.side_effect = _fake_chat
    brain = VayuBrain(settings=cfg, client=client)
    # Seed stale prior turn that previously contaminated F9/F10
    brain.history.extend([
        Message(role="user", content="earlier turn"),
        Message(role="assistant", content="the text box is empty and the screen appears blank"),
    ])

    agent = VayuAgent(brain=brain, registry=reg, capture_fn=_fake_capture)

    # 1. F9-style call: read_only + fresh_vision_turn=True -> zero tools & zero stale history
    events = list(
        agent.run_turn(
            "Read the question visible on my screen and state the correct answer concisely.",
            vision_mode="screen",
            vision_scope_override="read_only",
            fresh_vision_turn=True,
        )
    )
    assert any(ev.type == "content" and "Option B" in ev.text for ev in events)
    assert len(recorded_calls) == 1
    call1 = recorded_calls[0]
    assert "tools" not in call1  # empty tools (`[]`) omits tools key completely!
    msgs1 = call1["messages"]
    assert [m["role"] for m in msgs1] == ["system", "user"]
    assert msgs1[1]["images"] == ["RkFLRV9KUEVH"]
    assert all("screen appears blank" not in str(m.get("content") or "") for m in msgs1)

    # 2. Even full_tools vision turn MUST NOT include read_active_textbox (Ctrl+A / Ctrl+C)
    recorded_calls.clear()
    list(
        agent.run_turn(
            "Open notepad and summarize what is visible on my screen.",
            vision_mode="screen",
        )
    )
    tool_names = [t["function"]["name"] for t in recorded_calls[0].get("tools", [])]
    assert "read_active_textbox" not in tool_names


def test_strip_historical_images_and_active_turn_image_across_tool_loop(tmp_path: Path) -> None:
    # Direct _strip_historical_images check: preserves image on last user msg even with trailing tool messages
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "old", "images": ["OLD_IMG"]},
        {"role": "assistant", "content": "old reply"},
        {"role": "user", "content": "current", "images": ["CURR_IMG"]},
        {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "click_target_id", "arguments": {"target_id": 2}}}]},
        {"role": "tool", "content": "Clicked target [2]"},
    ]
    cleaned = _strip_historical_images(msgs)
    assert "images" not in cleaned[1]
    assert cleaned[3]["images"] == ["CURR_IMG"]

    # End-to-end 2-call tool loop in VayuBrain with fresh_turn=True: Call 2 retains active image, strips after final done
    cfg = _make_settings(tmp_path)
    reg = build_default_registry(cfg)
    payloads: list[dict[str, Any]] = []
    call_idx = 0

    def _tool_then_final(**kwargs: Any):
        nonlocal call_idx
        call_idx += 1
        payloads.append(kwargs)
        if call_idx == 1:
            yield {
                "message": {
                    "content": "",
                    "tool_calls": [{"function": {"name": "click_target_id", "arguments": {"target_id": 2}}}],
                },
                "done": False,
            }
            yield {"message": {"content": ""}, "done": True}
        else:
            yield {"message": {"content": "Selected option B."}, "done": False}
            yield {"message": {"content": ""}, "done": True}

    client = MagicMock()
    client.chat.side_effect = _tool_then_final
    brain = VayuBrain(settings=cfg, client=client)
    brain.history.extend([
        Message(role="user", content="stale"),
        Message(role="assistant", content="stale blank error"),
    ])

    agent = VayuAgent(
        brain=brain,
        registry=reg,
        capture_fn=_fake_capture,
        scan_targets_fn=lambda *_a, **_kw: [{"id": 2, "label": "B. Weak AI", "kind": "option", "cx": 400, "cy": 420}],
    )
    list(
        agent.run_turn(
            "Select correct option",
            vision_mode="screen",
            vision_scope_override="screen_action",
            fresh_vision_turn=True,
        )
    )
    assert len(payloads) == 2
    # Call 1 has image + only 5 scoped click tools
    assert payloads[0]["messages"][-1]["images"] == ["RkFLRV9KUEVH"]
    c1_tools = [t["function"]["name"] for t in payloads[0].get("tools", [])]
    assert set(c1_tools) == {
        "click_target_id",
        "click_screen_text",
        "click_ui_element",
        "mouse_action",
        "write_to_active_textbox",
    }
    # Call 2 still keeps active turn's image and excludes stale turns
    c2_msgs = payloads[1]["messages"]
    assert all("stale" not in str(m.get("content") or "") for m in c2_msgs)
    assert any(m.get("role") == "user" and m.get("images") == ["RkFLRV9KUEVH"] for m in c2_msgs)


def test_scan_screen_targets_filters_chrome_groups_options_and_prioritizes_content() -> None:
    fake_ocr = [
        # Top 14% browser tabs / URL bar / bookmarks (cy < 140 on 1000px screen)
        {"text": "New Tab", "x": 40, "y": 12, "w": 80, "h": 20, "cx": 80, "cy": 22},
        {"text": "Machine Learning", "x": 180, "y": 14, "w": 120, "h": 20, "cx": 240, "cy": 24},
        {"text": "https://quiz.example.com", "x": 220, "y": 55, "w": 260, "h": 22, "cx": 350, "cy": 66},
        # Quiz options (wrapped B option across 2 lines)
        {"text": "A. Strong AI", "x": 240, "y": 300, "w": 180, "h": 22, "cx": 330, "cy": 311},
        {"text": "B. Weak AI is designed to perform", "x": 240, "y": 360, "w": 320, "h": 22, "cx": 400, "cy": 371},
        {"text": "a specific narrow task accurately.", "x": 240, "y": 384, "w": 290, "h": 22, "cx": 385, "cy": 395},
        {"text": "C. Artificial Superintelligence", "x": 240, "y": 440, "w": 260, "h": 22, "cx": 370, "cy": 451},
        {"text": "Next", "x": 620, "y": 540, "w": 70, "h": 28, "cx": 655, "cy": 554},
        # Bottom taskbar (cy > 940 on 1000px screen)
        {"text": "Start", "x": 10, "y": 965, "w": 50, "h": 26, "cx": 35, "cy": 978},
    ]
    fake_uia = [
        {"name": "Close Tab", "control_type": "Button", "x": 280, "y": 16, "w": 18, "h": 18, "cx": 289, "cy": 25},
        # Generic UIA container overlapping B option should lose to OCR option label
        {"name": "ListItemContainer", "control_type": "ListItem", "x": 240, "y": 360, "w": 320, "h": 45, "cx": 400, "cy": 373},
    ]

    targets = scan_screen_targets(
        55,
        include_chrome=False,
        mon_bounds=(0, 1000),
        ocr_list_fn=lambda: fake_ocr,
        uia_list_fn=lambda: fake_uia,
        own_rects_fn=lambda: [],
    )
    labels = [t["label"] for t in targets]
    assert not any("New Tab" in l or "Machine Learning" in l or "https://" in l or "Close Tab" in l or "Start" in l for l in labels)
    assert targets[0]["id"] == 1 and targets[0]["label"].startswith("A. Strong AI")
    assert targets[1]["id"] == 2 and "Weak AI is designed to perform a specific narrow task accurately." in targets[1]["label"]
    assert targets[2]["id"] == 3 and targets[2]["label"].startswith("C. Artificial Superintelligence")
    assert targets[3]["id"] == 4 and targets[3]["label"] == "Next"

    # include_chrome=True retains browser chrome targets when explicitly requested
    with_chrome = scan_screen_targets(
        55,
        include_chrome=True,
        mon_bounds=(0, 1000),
        ocr_list_fn=lambda: fake_ocr,
        uia_list_fn=lambda: fake_uia,
        own_rects_fn=lambda: [],
    )
    assert any("Machine Learning" in t["label"] for t in with_chrome)
