"""Unit tests for SQLite WAL + FTS5 `MemoryStore` (strictly isolated in `tmp_path`)."""

from __future__ import annotations

import threading
from pathlib import Path

from vayu.memory.store import MemoryStore, sanitize_fts_query


def test_memory_store_fact_crud_dedupe_and_forget(tmp_path: Path) -> None:
    db_file = tmp_path / "memory.db"
    store = MemoryStore(db_file)
    try:
        f1 = store.save_fact("My favorite editor is VS Code", category="preferences", key="editor")
        assert f1["id"] == 1
        assert f1["deduplicated"] is False

        # Updating by same category + key deduplicates cleanly
        f1_dup = store.save_fact("My favorite editor is VS Code Insiders", category="preferences", key="editor")
        assert f1_dup["id"] == f1["id"]
        assert f1_dup["deduplicated"] is True

        # Exact-content duplicate with default key also deduplicates
        f2 = store.save_fact("I prefer dark theme", category="preferences")
        f2_dup = store.save_fact("  I  prefer DARK theme ", category="preferences")
        assert f2_dup["id"] == f2["id"]
        assert f2_dup["deduplicated"] is True

        facts = store.list_facts()
        assert len(facts) == 2

        # Soft-delete by ID removes from active list AND FTS index
        res = store.forget_fact(f1["id"])
        assert res["count"] == 1
        assert store.search_facts("VS Code") == []
        assert len(store.list_facts()) == 1

        # Soft-delete by query
        res2 = store.forget_fact("dark theme")
        assert res2["count"] == 1
        assert store.list_facts() == []
    finally:
        store.close()


def test_memory_store_fts5_punctuation_safety_and_sessions(tmp_path: Path) -> None:
    db_file = tmp_path / "memory.db"
    store = MemoryStore(db_file)
    try:
        store.save_fact("C++ binary-search complexity is O(log n)", category="coding")
        store.save_fact("Backend API port: 8080 (FastAPI)", category="work")

        # Adversarial FTS5 syntax chars (-, *, :, +, ", AND, OR, NOT, parens)
        safe_expr = sanitize_fts_query('C++ binary-search: O(log n) AND "OR" * -NOT')
        assert '"' in safe_expr

        hits = store.search_facts('C++ binary-search: O(log n) AND OR NOT * - "')
        assert len(hits) >= 1
        assert any("binary-search" in h["content"] for h in hits)

        s1 = store.start_session(mode="cli")
        s2 = store.start_session(mode="voice")
        store.log_message(s1, "user", "Let's benchmark Ollama qwen3.5:4b VRAM")
        store.log_message(s1, "assistant", "Measured 100.0% VRAM residency on RTX 4050.")
        store.log_message(s2, "user", "Check FastAPI port 8080")

        # Excluding current session s2 returns s1 archive only
        past_hits = store.search_history("VRAM RTX-4050: qwen3.5", exclude_session_id=s2)
        assert len(past_hits) >= 1
        assert all(h["session_id"] != s2 for h in past_hits)

        stats = store.get_stats()
        assert stats["active_facts"] == 2
        assert stats["sessions"] == 2
        assert stats["messages"] == 3
        assert stats["db_size_kb"] > 0.0
    finally:
        store.close()


def test_memory_store_thread_safety(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "concurrent.db")
    errors: list[Exception] = []
    sid = store.start_session("test")

    def _worker(idx: int) -> None:
        try:
            for j in range(5):
                store.save_fact(f"Thread {idx} saved item {j}", category="thread")
                store.log_message(sid, "user", f"Concurrent msg {idx}-{j}")
                store.search_facts(f"item {j}")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    store.close()
    assert errors == []
