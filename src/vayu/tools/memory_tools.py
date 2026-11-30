"""LLM-callable persistent memory tools backed by Vayu's SQLite FTS5 `MemoryStore`."""

from __future__ import annotations

from vayu.memory.store import MemoryStore


def remember_fact(fact: str, category: str = "general", *, store: MemoryStore) -> str:
    """Persist a user preference, detail, or recurring note across sessions."""
    cleaned = " ".join(fact.strip().split())
    if not cleaned:
        return "Error: Fact cannot be empty."
    saved = store.save_fact(cleaned, category=category, pinned=True)
    status = "Updated existing memory" if saved.get("deduplicated") else "Saved memory"
    return f"{status} [#{saved['id']}] ({saved['category']}): {saved['content']}"


def recall_memory(query: str = "", *, store: MemoryStore) -> str:
    """Recall saved facts and archived conversation snippets matching `query`."""
    cleaned = " ".join(query.strip().split())
    if not cleaned:
        facts = store.list_facts(limit=10)
        if not facts:
            return "No saved memories yet."
        lines = [f"Saved facts ({len(facts)}):"]
        for row in facts:
            lines.append(f"- [#{row['id']} | {row['category']}] {row['content']}")
        return "\n".join(lines)

    facts = store.search_facts(cleaned, limit=5)
    history = store.search_history(cleaned, limit=3)
    if not facts and not history:
        return f"No stored memories or past chat snippets matched '{cleaned}'."

    lines: list[str] = []
    if facts:
        lines.append("Matching facts:")
        for row in facts:
            lines.append(f"- [#{row['id']} | {row['category']}] {row['content']}")
    if history:
        lines.append("Matching past conversations:")
        for row in history:
            snippet = " ".join(str(row["content"]).split())
            if len(snippet) > 160:
                snippet = snippet[:157] + "..."
            lines.append(f"- [session #{row['session_id']} | {row['role']}] {snippet}")
    return "\n".join(lines)


def forget_fact(query: str, *, store: MemoryStore) -> str:
    """Soft-delete stored fact(s) matching an ID or query string."""
    cleaned = query.strip()
    if not cleaned:
        return "Error: Specify a fact ID or text to forget."
    res = store.forget_fact(cleaned)
    count = int(res.get("count", 0))
    if count == 0:
        return f"No active saved fact matched '{cleaned}'."
    removed = res.get("removed", [])
    summary = "; ".join(f"[#{r['id']}] {r['content']}" for r in removed[:3])
    return f"Forgot {count} fact(s): {summary}"
