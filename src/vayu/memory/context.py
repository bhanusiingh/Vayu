"""Fast (<5 ms) SQLite memory context builder and RollingContextGuard for long conversations."""

from __future__ import annotations

from typing import Sequence

from vayu.core.types import Message
from vayu.memory.store import MemoryStore


class RollingContextGuard:
    """Keeps a bounded rolling digest of evicted turns when sliding-window history trims."""

    def __init__(self, *, max_chars: int = 600) -> None:
        self.max_chars = max(0, int(max_chars))
        self._entries: list[str] = []

    def clear(self) -> None:
        """Reset the rolling digest."""
        self._entries.clear()

    def record_evicted_messages(self, evicted: Sequence[Message]) -> None:
        """Summarize evicted history turns into compact bullet lines capped at `max_chars`."""
        if not evicted or self.max_chars <= 0:
            return

        groups: list[list[Message]] = []
        current: list[Message] = []
        for msg in evicted:
            if msg.role == "user" and current:
                groups.append(current)
                current = [msg]
            else:
                current.append(msg)
        if current:
            groups.append(current)

        for group in groups:
            user_text = ""
            tools_used: list[str] = []
            assistant_text = ""
            for m in group:
                if m.role == "user" and not user_text:
                    user_text = " ".join(m.content.split())
                elif m.role == "tool" and m.tool_name:
                    if m.tool_name not in tools_used:
                        tools_used.append(m.tool_name)
                elif m.role == "assistant" and m.content.strip():
                    assistant_text = " ".join(m.content.split())

            user_short = (user_text[:56] + "...") if len(user_text) > 59 else (user_text or "(turn)")
            if tools_used:
                tools_str = ",".join(tools_used[:3])
                outcome = f"[{tools_str}] {assistant_text[:45]}" if assistant_text else f"ran {tools_str}"
            elif assistant_text:
                outcome = (assistant_text[:60] + "...") if len(assistant_text) > 63 else assistant_text
            else:
                outcome = "done"

            line = f"- {user_short} -> {outcome.strip()}"
            if len(line) > 140:
                line = line[:137] + "..."
            self._entries.append(line)

        self._enforce_char_cap()

    def format_digest(self) -> str:
        """Return bounded earlier-session summary block, or empty string if none."""
        if not self._entries or self.max_chars <= 0:
            return ""
        header = "Earlier in this session:"
        body = "\n".join(self._entries)
        combined = f"{header}\n{body}"
        if len(combined) > self.max_chars:
            return combined[: self.max_chars].rstrip()
        return combined

    def _enforce_char_cap(self) -> None:
        header_len = len("Earlier in this session:\n")
        if self.max_chars <= header_len:
            self._entries.clear()
            return
        while len(self._entries) > 1 and len(self.format_digest()) > self.max_chars:
            self._entries.pop(0)
        if self._entries and len(self.format_digest()) > self.max_chars:
            allowed = max(10, self.max_chars - header_len)
            self._entries[0] = self._entries[0][: allowed - 3] + "..."


class MemoryContextBuilder:
    """Assembles pinned facts and top FTS5 matches under a strict character ceiling (<5 ms)."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        max_pinned_facts: int = 8,
        max_inject_chars: int = 1200,
        max_matched_snippets: int = 3,
    ) -> None:
        self.store = store
        self.max_pinned_facts = max(0, int(max_pinned_facts))
        self.max_inject_chars = max(0, int(max_inject_chars))
        self.max_matched_snippets = max(0, int(max_matched_snippets))

    def build_memory_block(
        self,
        user_text: str,
        *,
        current_session_id: int | None = None,
    ) -> str:
        """Build compact persistent memory block bounded by `max_inject_chars`."""
        if self.max_inject_chars <= 0:
            return ""

        sections: list[str] = []
        used_chars = 0
        seen_fact_ids: set[int] = set()

        def _append_section(title: str, lines: list[str]) -> None:
            nonlocal used_chars
            if not lines:
                return
            sep = 2 if sections else 0
            block_header = f"{title}\n"
            if used_chars + sep + len(block_header) >= self.max_inject_chars:
                return

            kept_lines: list[str] = []
            running = used_chars + sep + len(block_header)
            for ln in lines:
                extra = len(ln) + (1 if kept_lines else 0)
                if running + extra <= self.max_inject_chars:
                    kept_lines.append(ln)
                    running += extra
                else:
                    remaining = self.max_inject_chars - running - (1 if kept_lines else 0)
                    if not kept_lines and remaining >= 16:
                        kept_lines.append(ln[: remaining - 3] + "...")
                        running = self.max_inject_chars
                    break

            if kept_lines:
                sections.append(block_header + "\n".join(kept_lines))
                used_chars = running

        if self.max_pinned_facts > 0:
            pinned = self.store.list_facts(pinned_only=True, limit=self.max_pinned_facts)
            pinned_lines: list[str] = []
            for row in pinned:
                seen_fact_ids.add(int(row["id"]))
                cat = row.get("category") or "general"
                content = str(row["content"])
                pinned_lines.append(f"- [{cat}] {content}")
            _append_section("Remembered user facts:", pinned_lines)

        cleaned_query = " ".join(user_text.strip().split())
        if cleaned_query and self.max_matched_snippets > 0:
            matched_lines: list[str] = []
            fact_hits = self.store.search_facts(cleaned_query, limit=self.max_matched_snippets + 4)
            for row in fact_hits:
                fid = int(row["id"])
                if fid in seen_fact_ids:
                    continue
                seen_fact_ids.add(fid)
                cat = row.get("category") or "general"
                matched_lines.append(f"- [fact/{cat}] {row['content']}")
                if len(matched_lines) >= self.max_matched_snippets:
                    break

            remaining_slots = self.max_matched_snippets - len(matched_lines)
            if remaining_slots > 0:
                msg_hits = self.store.search_history(
                    cleaned_query,
                    exclude_session_id=current_session_id,
                    limit=remaining_slots,
                )
                for row in msg_hits:
                    snippet = " ".join(str(row["content"]).split())
                    if len(snippet) > 140:
                        snippet = snippet[:137] + "..."
                    matched_lines.append(f"- [past {row['role']}] {snippet}")
                    if len(matched_lines) >= self.max_matched_snippets:
                        break

            _append_section("Relevant past memory:", matched_lines)

        result = "\n\n".join(sections)
        if len(result) > self.max_inject_chars:
            return result[: self.max_inject_chars].rstrip()
        return result
