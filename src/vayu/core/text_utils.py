"""Speech-vs-display text cleaning and streaming sentence chunking utilities."""

from __future__ import annotations

import re

DEFAULT_CODE_CUE = "I've displayed the code on screen."

_FENCED_BLOCK_RE = re.compile(r"(?:```|~~~)[^\n]*\n?[\s\S]*?(?:```|~~~)")
_UNCLOSED_FENCE_RE = re.compile(r"(?:```|~~~)[\s\S]*$")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_HEADING_LINE_RE = re.compile(r"(?m)^\s*#{1,6}\s*")
_STRAY_HASH_RE = re.compile(r"(?<![A-Za-z0-9])#+")
_BLOCKQUOTE_RE = re.compile(r"(?m)^\s*>\s?")
_HR_RE = re.compile(r"(?m)^\s*(?:[-*_]\s*){3,}$")
_LIST_BULLET_RE = re.compile(r"(?m)^\s*[-*+]\s+")
_INLINE_CODE_RE = re.compile(r"`([^`]*)`")
_BOLD_ITALIC_RE = re.compile(r"\*\*\*([^*]+)\*\*\*")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"\*([^*]+)\*")
_UNDER_BOLD_RE = re.compile(r"__([^_]+)__")
_UNDER_ITALIC_RE = re.compile(r"(?<!\w)_([^_]+)_(?!\w)")
_STRIKE_RE = re.compile(r"~~([^~]+)~~")
_WHITESPACE_RE = re.compile(r"\s+")


def split_for_speech(
    markdown_text: str,
    *,
    code_cue: str | None = DEFAULT_CODE_CUE,
) -> str:
    """Convert Markdown assistant output into clean, speakable plain text.

    Strips fenced code blocks (substituting `code_cue` only if stripping code leaves
    no speakable prose), removes markdown symbols (`**`, `` ` ``, `#`, etc.), and
    collapses whitespace into single spaces.
    """
    if not markdown_text:
        return ""

    had_code_block = False

    def _strip_fence(_match: re.Match[str]) -> str:
        nonlocal had_code_block
        had_code_block = True
        return " "

    text = _FENCED_BLOCK_RE.sub(_strip_fence, markdown_text)
    text = _UNCLOSED_FENCE_RE.sub(_strip_fence, text)

    # Links & images -> keep human-readable label/alt text
    text = _MD_IMAGE_RE.sub(lambda m: f" {m.group(1)} " if m.group(1) else " ", text)
    text = _MD_LINK_RE.sub(r"\1", text)

    # Line-level markdown syntax
    text = _HR_RE.sub(" ", text)
    text = _HEADING_LINE_RE.sub("", text)
    text = _BLOCKQUOTE_RE.sub("", text)
    text = _LIST_BULLET_RE.sub("", text)

    # Inline formatting & leftover markdown tokens
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = _BOLD_ITALIC_RE.sub(r"\1", text)
    text = _BOLD_RE.sub(r"\1", text)
    text = _ITALIC_RE.sub(r"\1", text)
    text = _UNDER_BOLD_RE.sub(r"\1", text)
    text = _UNDER_ITALIC_RE.sub(r"\1", text)
    text = _STRIKE_RE.sub(r"\1", text)
    text = _STRAY_HASH_RE.sub("", text)
    text = text.replace("**", "").replace("`", "")

    cleaned = _WHITESPACE_RE.sub(" ", text).strip()
    if not cleaned and had_code_block and code_cue:
        return code_cue
    return cleaned


def _is_speakable(text: str) -> bool:
    """Return True if text contains at least one alphanumeric character to speak."""
    return any(ch.isalnum() for ch in text)


class SentenceBuffer:
    """Stateful streaming helper that yields speakable sentences for Phase 3 TTS.

    Accepts incoming text deltas and immediately emits complete cleaned sentences on
    `.`, `!`, `?`, or newline boundaries while skipping content inside fenced code
    blocks (`` ```...``` ``).
    """

    def __init__(self, *, early_first_chunk: bool = False) -> None:
        self.early_first_chunk = bool(early_first_chunk)
        self._scan_buf: str = ""
        self._prose_buf: str = ""
        self._in_code_block: bool = False
        self._emitted_count: int = 0

    def reset(self) -> None:
        """Clear all buffered state."""
        self._scan_buf = ""
        self._prose_buf = ""
        self._in_code_block = False
        self._emitted_count = 0

    def feed(self, delta: str) -> list[str]:
        """Consume a streamed text delta and return any newly completed sentences."""
        if not delta:
            return []

        self._scan_buf += delta
        self._consume_scan_buffer()
        return self._extract_sentences()

    def flush(self) -> list[str]:
        """Flush any trailing unfinished prose at the end of a turn."""
        if self._scan_buf and not self._in_code_block:
            self._prose_buf += self._scan_buf
        self._scan_buf = ""

        remainder = split_for_speech(self._prose_buf, code_cue=None)
        self.reset()
        if remainder and _is_speakable(remainder):
            return [remainder]
        return []

    def _consume_scan_buffer(self) -> None:
        """Partition `_scan_buf` into skipped fenced code blocks and `_prose_buf`."""
        while self._scan_buf:
            fence_idx = self._scan_buf.find("```")
            if self._in_code_block:
                if fence_idx != -1:
                    self._scan_buf = self._scan_buf[fence_idx + 3 :]
                    self._in_code_block = False
                    continue
                # Retain up to 2 trailing chars in case closing ``` spans chunks
                if len(self._scan_buf) > 2:
                    self._scan_buf = self._scan_buf[-2:]
                break

            if fence_idx != -1:
                if fence_idx > 0:
                    self._prose_buf += self._scan_buf[:fence_idx]
                self._scan_buf = self._scan_buf[fence_idx + 3 :]
                self._in_code_block = True
                continue

            # Retain up to 2 trailing backticks in case opening ``` spans chunks
            trailing_ticks = len(self._scan_buf) - len(self._scan_buf.rstrip("`"))
            hold = min(trailing_ticks, 2)
            if hold > 0:
                if len(self._scan_buf) > hold:
                    self._prose_buf += self._scan_buf[:-hold]
                    self._scan_buf = self._scan_buf[-hold:]
                break

            self._prose_buf += self._scan_buf
            self._scan_buf = ""

    def _extract_sentences(self) -> list[str]:
        """Split complete sentences from `_prose_buf` on `.`, `!`, `?`, or `\n`."""
        emitted: list[str] = []
        text = self._prose_buf
        start = 0
        i = 0
        length = len(text)

        while i < length:
            ch = text[i]
            is_boundary = False

            if ch == "\n":
                is_boundary = True
                end = i
                next_start = i + 1
            elif ch in ("!", "?"):
                is_boundary = True
                end = i + 1
                next_start = i + 1
            elif ch == ".":
                # Keep ellipses ("...") together when next char is already buffered
                if i + 1 < length and text[i + 1] == ".":
                    i += 1
                    continue
                # Avoid splitting decimal numbers like 3.14 when digits are buffered
                if i > 0 and text[i - 1].isdigit() and i + 1 < length and text[i + 1].isdigit():
                    i += 1
                    continue
                is_boundary = True
                end = i + 1
                next_start = i + 1
            else:
                i += 1
                continue

            if is_boundary:
                raw_chunk = text[start:end]
                cleaned = split_for_speech(raw_chunk, code_cue=None)
                if cleaned and _is_speakable(cleaned):
                    emitted.append(cleaned)
                    self._emitted_count += 1
                start = next_start
                i = next_start

        remainder = text[start:]
        if (
            self.early_first_chunk
            and self._emitted_count == 0
            and not emitted
            and len(remainder.strip()) >= 35
        ):
            for clause_match in re.finditer(r"(?:,\s+|;\s+|:\s+|\s+—\s+)", remainder):
                candidate_raw = remainder[: clause_match.end()]
                candidate_clean = split_for_speech(candidate_raw, code_cue=None)
                if len(candidate_clean) >= 35 and _is_speakable(candidate_clean):
                    emitted.append(candidate_clean)
                    self._emitted_count += 1
                    remainder = remainder[clause_match.end() :]
                    break

        self._prose_buf = remainder
        return emitted
