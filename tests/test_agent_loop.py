"""Unit tests for `VayuAgent` multi-step tool loop, fast-path bypass, and safety confirmations."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vayu.config import Settings
from vayu.core.agent import VayuAgent
from vayu.core.brain import VayuBrain
from vayu.core.fast_path import FastPathRouter
from vayu.tools import build_default_registry


def _make_settings() -> Settings:
    return Settings(
        _env_file=None,
        OLLAMA_HOST="http://127.0.0.1:11434",
        MODEL_NAME="qwen3.5:4b",
        NUM_CTX=16384,
        KEEP_ALIVE="-1",
        DEFAULT_THINK=False,
        MAX_HISTORY_TURNS=16,
        TEMPERATURE=0.4,
    )


def test_agent_fast_path_bypasses_llm_and_syncs_history() -> None:
    mock_client = MagicMock()
    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    registry = build_default_registry()
    agent = VayuAgent(brain=brain, registry=registry, fast_path=FastPathRouter())

    events = list(agent.run_turn("what time is it"))

    assert [e.type for e in events] == ["fast_path", "content", "done"]
    assert events[0].tool_name == "get_current_time"
    assert events[2].used_fast_path is True
    assert events[2].latency_ms is not None and events[2].latency_ms < 50.0
    mock_client.chat.assert_not_called()

    # History stays synchronized for follow-up LLM turns
    assert len(brain.history) == 2
    assert brain.history[0].role == "user" and brain.history[0].content == "what time is it"
    assert brain.history[1].role == "assistant" and len(brain.history[1].content) > 0


def test_agent_skips_fast_path_for_deep_think_or_images() -> None:
    mock_client = MagicMock()
    mock_client.chat.return_value = iter(
        [
            {"message": {"role": "assistant", "thinking": "Checking...", "content": "Now."}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 2, "eval_duration": 20_000_000},
        ]
    )
    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry(), fast_path=FastPathRouter())

    events = list(agent.run_turn("what time is it", think=True))
    assert any(e.type == "thinking" for e in events)
    assert events[-1].used_fast_path is False
    mock_client.chat.assert_called_once()


def test_agent_multistep_tool_chaining_creates_and_reads_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        # Step 1: model emits create_and_write_file
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "create_and_write_file",
                                    "arguments": {
                                        "file_path": "desktop/bs.cpp",
                                        "content": "// binary search",
                                    },
                                }
                            }
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 10, "eval_duration": 100_000_000},
            ]
        ),
        # Step 2: model emits read_file to verify
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "read_file",
                                    "arguments": {"file_path": "desktop/bs.cpp"},
                                }
                            }
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 8, "eval_duration": 80_000_000},
            ]
        ),
        # Step 3: final user response
        iter(
            [
                {"message": {"role": "assistant", "content": "Created and verified desktop/bs.cpp."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 6, "eval_duration": 60_000_000},
            ]
        ),
    ]

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry(), fast_path=FastPathRouter())

    events = list(agent.run_turn("Create desktop/bs.cpp with binary search and read it back"))

    tool_results = [e for e in events if e.type == "tool_result"]
    assert [e.tool_name for e in tool_results] == ["create_and_write_file", "read_file"]
    assert tool_results[0].tool_result is not None and tool_results[0].tool_result.success is True
    assert tool_results[1].tool_result is not None and tool_results[1].tool_result.output == "// binary search"

    final_text = "".join(e.text for e in events if e.type == "content")
    assert final_text == "Created and verified desktop/bs.cpp."

    # Verify history carries user -> assistant(tc) -> tool -> assistant(tc) -> tool -> assistant
    roles = [m.role for m in brain.history]
    assert roles == ["user", "assistant", "tool", "assistant", "tool", "assistant"]
    assert brain.history[2].tool_name == "create_and_write_file"
    assert brain.history[4].tool_name == "read_file"


def test_agent_confirmation_accept_and_reject(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    target = tmp_path / "Desktop" / "sample.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("keep me", encoding="utf-8")

    trash_mock = MagicMock()
    monkeypatch.setattr("vayu.tools.filesystem.send2trash", trash_mock)

    def _mock_delete_turn():
        return [
            iter(
                [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {"function": {"name": "delete_path", "arguments": {"path": "desktop/sample.txt"}}}
                            ],
                        },
                        "done": False,
                    },
                    {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
                ]
            ),
            iter(
                [
                    {"message": {"role": "assistant", "content": "Done."}, "done": False},
                    {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 2, "eval_duration": 20_000_000},
                ]
            ),
        ]

    # 1. Rejection path
    mock_client_reject = MagicMock()
    mock_client_reject.chat.side_effect = _mock_delete_turn()
    agent_reject = VayuAgent(
        brain=VayuBrain(settings=_make_settings(), client=mock_client_reject),
        registry=build_default_registry(),
    )
    events_reject = list(
        agent_reject.run_turn(
            "delete desktop/sample.txt",
            confirm_callback=lambda name, args: False,
        )
    )
    res_reject = [e for e in events_reject if e.type == "tool_result"][0].tool_result
    assert res_reject is not None
    assert res_reject.cancelled is True
    assert res_reject.output == "Action cancelled by user."
    trash_mock.assert_not_called()

    # 2. Acceptance path
    mock_client_accept = MagicMock()
    mock_client_accept.chat.side_effect = _mock_delete_turn()
    agent_accept = VayuAgent(
        brain=VayuBrain(settings=_make_settings(), client=mock_client_accept),
        registry=build_default_registry(),
    )
    events_accept = list(
        agent_accept.run_turn(
            "delete desktop/sample.txt",
            confirm_callback=lambda name, args: True,
        )
    )
    res_accept = [e for e in events_accept if e.type == "tool_result"][0].tool_result
    assert res_accept is not None
    assert res_accept.success is True
    trash_mock.assert_called_once_with(str(target.resolve()))


def test_agent_stops_duplicate_side_effect_tool_calls_without_looping() -> None:
    call_count = 0

    def _mock_open_in_browser(browser: str, url: str = "", profile: str = "") -> str:
        nonlocal call_count
        call_count += 1
        return f"Opened {browser} at {url}."

    registry = build_default_registry()
    registry.register(
        name="open_in_browser",
        description="Test override",
        parameters={
            "type": "object",
            "properties": {
                "browser": {"type": "string"},
                "url": {"type": "string"},
                "profile": {"type": "string"},
            },
            "required": ["browser"],
        },
        handler=_mock_open_in_browser,
    )

    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        # Iteration 1: model calls open_in_browser once
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "open_in_browser", "arguments": {"browser": "brave", "url": "whatsapp"}}}
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
        # Iteration 2: model attempts identical duplicate call again
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "open_in_browser", "arguments": {"browser": "brave", "url": "whatsapp"}}}
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
        # Final fallback text-only response (tools=None)
        iter(
            [
                {"message": {"role": "assistant", "content": "Opened WhatsApp in Brave."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
    ]

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=registry)
    events = list(agent.run_turn("can you please open whatsapp in brave for me"))

    assert call_count == 1
    final_text = "".join(e.text for e in events if e.type == "content")
    assert "Opened WhatsApp in Brave" in final_text
    # Ensure final fallback call was forced without tools
    assert mock_client.chat.call_args_list[-1].kwargs.get("tools") is None


def test_agent_stops_browser_control_not_open_loop() -> None:
    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        # Step 1: calls browser_control(close) when Playwright browser isn't open
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "browser_control", "arguments": {"action": "close"}}}
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 3, "eval_duration": 30_000_000},
            ]
        ),
        # Step 2: attempts browser_control again (or another action)
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "browser_control", "arguments": {"action": "pause"}}}
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 3, "eval_duration": 30_000_000},
            ]
        ),
        # Step 3: text-only fallback
        iter(
            [
                {"message": {"role": "assistant", "content": "Vayu's controlled browser isn't open."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
    ]

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry())
    events = list(agent.run_turn("please check and handle playback"))

    tool_results = [e for e in events if e.type == "tool_result"]
    assert len(tool_results) == 1
    assert "not currently open" in (tool_results[0].tool_result.output or "").lower()
    assert mock_client.chat.call_args_list[-1].kwargs.get("tools") is None


def test_agent_memory_fast_path_persists_across_instances(tmp_path: Path) -> None:
    from vayu.memory.store import MemoryStore

    db_path = tmp_path / "agent_mem.db"
    store1 = MemoryStore(db_path)
    reg1 = build_default_registry(_make_settings(), memory_store=store1)
    agent1 = VayuAgent(
        brain=VayuBrain(settings=_make_settings(), client=MagicMock()),
        registry=reg1,
        fast_path=FastPathRouter(),
        memory_store=store1,
    )
    ev1 = list(agent1.run_turn("remember that my favorite city is Bengaluru"))
    assert ev1[0].tool_name == "remember_fact"
    store1.close()
    reg1.browser_controller.close()  # type: ignore[attr-defined]

    store2 = MemoryStore(db_path)
    reg2 = build_default_registry(_make_settings(), memory_store=store2)
    agent2 = VayuAgent(
        brain=VayuBrain(settings=_make_settings(), client=MagicMock()),
        registry=reg2,
        fast_path=FastPathRouter(),
        memory_store=store2,
    )
    ev2 = list(agent2.run_turn("what do you remember about me"))
    assert ev2[0].tool_name == "recall_memory"
    assert "Bengaluru" in ev2[1].text
    store2.close()
    reg2.browser_controller.close()  # type: ignore[attr-defined]


def test_agent_recovers_once_from_ollama_xml_syntax_error() -> None:
    import ollama

    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        # Attempt 0: Ollama raises XML syntax error status -1 during tool call parsing
        ollama.ResponseError(
            "XML syntax error on line 3: element <function> closed by </parameter>",
            status_code=-1,
        ),
        # Attempt 1 (auto-retried once with recovery nudge): returns crisp short tool call
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "get_current_time", "arguments": {}}}
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
        # Final answer turn
        iter(
            [
                {"message": {"role": "assistant", "content": "Checked time cleanly after recovery."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 5, "eval_duration": 50_000_000},
            ]
        ),
    ]

    brain = VayuBrain(settings=_make_settings(), client=mock_client)
    agent = VayuAgent(brain=brain, registry=build_default_registry(), fast_path=FastPathRouter())

    events = list(agent.run_turn("check time using tool after complex query"))
    assert mock_client.chat.call_count == 3
    retry_sys = mock_client.chat.call_args_list[1].kwargs["messages"][0]["content"]
    assert "invalid XML syntax" in retry_sys
    assert "2-5 words" in retry_sys
    assert any(e.type == "tool_result" and e.tool_name == "get_current_time" for e in events)
    assert "Checked time cleanly" in "".join(e.text for e in events if e.type == "content")

    # Persistent failure on BOTH attempts must raise after exact 1 retry (never loop)
    bad_client = MagicMock()
    bad_client.chat.side_effect = [
        ollama.ResponseError("XML syntax error on line 3: closed by </parameter>", status_code=-1),
        ollama.ResponseError("XML syntax error on line 3: closed by </parameter>", status_code=-1),
    ]
    bad_agent = VayuAgent(brain=VayuBrain(settings=_make_settings(), client=bad_client), registry=build_default_registry())
    with pytest.raises(ollama.ResponseError):
        list(bad_agent.run_turn("please check everything via tool"))
    assert bad_client.chat.call_count == 2
