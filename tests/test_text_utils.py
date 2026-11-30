"""Unit tests for `vayu.core.text_utils` (`split_for_speech` and `SentenceBuffer`)."""

from __future__ import annotations

from vayu.core.text_utils import DEFAULT_CODE_CUE, SentenceBuffer, split_for_speech


def test_split_for_speech_strips_markdown_symbols_and_collapses_whitespace() -> None:
    raw = """
    ### Binary Search

    Use **low** and *high* pointers with `mid = low + (high - low) / 2`.
    - Runs in __logarithmic__ time.
    > Keep `num_ctx` at 16384.
    See [the docs](https://example.com) for details.
    """
    result = split_for_speech(raw)
    assert "#" not in result
    assert "**" not in result
    assert "`" not in result
    assert "https://example.com" not in result
    assert "num_ctx" in result
    assert (
        result
        == "Binary Search Use low and high pointers with mid = low + (high - low) / 2. "
        "Runs in logarithmic time. Keep num_ctx at 16384. See the docs for details."
    )


def test_split_for_speech_strips_fenced_code_blocks_with_prose() -> None:
    raw = (
        "Here is binary search in C++:\n\n"
        "```cpp\n"
        "#include <vector>\n"
        "int bs(const std::vector<int>& a, int t) { return -1; }\n"
        "```\n\n"
        "It runs in O(log n) time and O(1) space."
    )
    result = split_for_speech(raw)
    assert "vector" not in result
    assert "#include" not in result
    assert "```" not in result
    assert result == "Here is binary search in C++: It runs in O(log n) time and O(1) space."


def test_split_for_speech_adds_cue_only_when_code_only() -> None:
    code_only = "```cpp\nint main() { return 0; }\n```"
    assert split_for_speech(code_only) == DEFAULT_CODE_CUE
    assert split_for_speech(code_only, code_cue=None) == ""


def test_split_for_speech_strips_unclosed_trailing_fence() -> None:
    partial = "Starting implementation.\n```python\ndef solve():\n    return 42"
    assert split_for_speech(partial) == "Starting implementation."


def test_split_for_speech_handles_empty_input() -> None:
    assert split_for_speech("") == ""
    assert split_for_speech("   \n\t  ") == ""


def test_sentence_buffer_emits_immediately_on_boundaries() -> None:
    buf = SentenceBuffer()
    assert buf.feed("Hello **Vayu**") == []
    assert buf.feed("! How are ") == ["Hello Vayu!"]
    assert buf.feed("you?\nNext line\nAnd more") == ["How are you?", "Next line"]
    assert buf.feed(" finishes here.") == ["And more finishes here."]
    assert buf.flush() == []


def test_sentence_buffer_skips_fenced_code_blocks_even_when_split() -> None:
    buf = SentenceBuffer()
    chunks = [
        "Here is ",
        "the code:\n",
        "``",  # split opening fence
        "`cpp\n",
        "#include <iostream>\n",
        "int main() { std::cout << \"Hi!\"; return 0; }\n",
        "``",  # split closing fence
        "`\n",
        "Time complexity is ",
        "O(1).",
    ]
    emitted: list[str] = []
    for chunk in chunks:
        emitted.extend(buf.feed(chunk))
    emitted.extend(buf.flush())

    assert emitted == [
        "Here is the code:",
        "Time complexity is O(1).",
    ]


def test_sentence_buffer_preserves_decimals_and_ellipses_within_buffer() -> None:
    buf = SentenceBuffer()
    emitted = buf.feed("Pi is roughly 3.14 and waiting... Done!")
    assert emitted == ["Pi is roughly 3.14 and waiting...", "Done!"]
    assert buf.flush() == []


def test_sentence_buffer_flush_and_reset() -> None:
    buf = SentenceBuffer()
    assert buf.feed("Incomplete trailing thought") == []
    assert buf.flush() == ["Incomplete trailing thought"]
    assert buf.flush() == []

    buf.feed("Buffered text")
    buf.reset()
    assert buf.flush() == []


def test_sentence_buffer_early_first_clause_only_when_enabled() -> None:
    default_buf = SentenceBuffer()
    assert default_buf.feed("Checking your Windows desktop folder right now, please wait") == []

    early_buf = SentenceBuffer(early_first_chunk=True)
    emitted = early_buf.feed("Checking your Windows desktop folder right now, please wait a moment")
    assert emitted == ["Checking your Windows desktop folder right now,"]
    assert early_buf.feed(", and more text") == []
    assert early_buf.flush() == ["please wait a moment, and more text"]
