"""Unit tests for `MemoryContextBuilder` (<10ms recall, char cap) and `RollingContextGuard`."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock

from vayu.config import Settings
from vayu.core.agent import VayuAgent
from vayu.core.brain import VayuBrain
from vayu.core.prompts import VAYU_SYSTEM_PROMPT
from vayu.memory.context import MemoryContextBuilder, RollingContextGuard
from vayu.memory.store import MemoryStore
from vayu.tools import build_default_registry


def test_memory_context_builder_recall_speed_and_char_cap(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "ctx.db")
    try:
        for i in range(12):
            store.save_fact(f"Pinned user preference #{i}: detail payload " + ("x" * 120), pinned=True)
        s_old = store.start_session("cli")
        s_curr = store.start_session("cli")
        store.log_message(s_old, "user", "Deployment uses Docker port 9090 on Windows")
        store.log_message(s_curr, "user", "Current session turn about Docker port 9090")

        builder = MemoryContextBuilder(
            store,
            max_pinned_facts=8,
            max_inject_chars=1200,
            max_matched_snippets=3,
        )

        # Warm first query then benchmark recall speed strictly under 10ms
        _ = builder.build_memory_block("Docker port 9090", current_session_id=s_curr)
        t0 = time.perf_counter()
        block = builder.build_memory_block("Docker port 9090", current_session_id=s_curr)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert elapsed_ms < 10.0
        assert len(block) <= 1200
        assert "Remembered user facts:" in block
        assert "Current session turn" not in block
    finally:
        store.close()


def test_rolling_context_guard_preserves_evicted_turns_and_keeps_global_prompt_clean(
    tmp_path: Path,
) -> None:
    store = MemoryStore(tmp_path / "rolling.db")
    store.save_fact("My dog's name is Bruno", category="personal", pinned=True)

    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        iter(
            [
                {"message": {"role": "assistant", "content": f"Reply {i}"}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 3, "eval_duration": 30_000_000},
            ]
        )
        for i in range(4)
    ]

    settings = Settings(
        _env_file=None,
        MAX_HISTORY_TURNS=2,
        MEMORY_DB_PATH=str(tmp_path / "rolling.db"),
        DEFAULT_THINK=False,
    )
    guard = RollingContextGuard(max_chars=600)
    brain = VayuBrain(settings=settings, client=mock_client, context_guard=guard)
    registry = build_default_registry(settings, memory_store=store)
    agent = VayuAgent(brain=brain, registry=registry, memory_store=store)

    try:
        orig_global = VAYU_SYSTEM_PROMPT
        list(agent.run_turn("Remember Bruno topic alpha"))
        list(agent.run_turn("Discuss topic beta"))
        list(agent.run_turn("Discuss topic gamma"))
        # Turn 4: MAX_HISTORY_TURNS=2 means alpha was evicted into RollingContextGuard
        list(agent.run_turn("What about Bruno?"))

        last_msgs = mock_client.chat.call_args_list[-1].kwargs["messages"]
        sys_prompt_sent = last_msgs[0]["content"]
        assert "My dog's name is Bruno" in sys_prompt_sent
        assert "Earlier in this session:" in sys_prompt_sent
        assert "Remember Bruno topic alpha" in sys_prompt_sent
        assert len(guard.format_digest()) <= 600

        # Global VAYU_SYSTEM_PROMPT must never be mutated
        assert VAYU_SYSTEM_PROMPT == orig_global

        brain.clear_history()
        assert guard.format_digest() == ""
    finally:
        store.close()
        registry.browser_controller.close()  # type: ignore[attr-defined]
