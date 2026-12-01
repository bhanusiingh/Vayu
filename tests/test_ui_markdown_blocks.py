"""Unit tests for `vayu.ui.markdown_blocks` (prose/code splitting, language badges, HTML)."""

from __future__ import annotations

from vayu.ui.markdown_blocks import (
    markdown_prose_to_html,
    normalize_language_label,
    parse_response_blocks,
)


def test_parse_response_blocks_splits_prose_and_code_preserving_exact_indentation() -> None:
    raw = (
        "Here is binary search in C++:\n\n"
        "```cpp\n"
        "#include <vector>\n"
        "int bs(const std::vector<int>& a, int t) {\n"
        "    return -1;\n"
        "}\n"
        "```\n\n"
        "Runs in O(log n) time and O(1) space."
    )
    segments = parse_response_blocks(raw)
    assert len(segments) == 3
    assert segments[0].kind == "prose"
    assert segments[0].text == "Here is binary search in C++:"
    assert segments[1].kind == "code"
    assert segments[1].language == "C++"
    assert segments[1].closed is True
    assert segments[1].text == (
        "#include <vector>\n"
        "int bs(const std::vector<int>& a, int t) {\n"
        "    return -1;\n"
        "}"
    )
    assert segments[2].kind == "prose"
    assert segments[2].text == "Runs in O(log n) time and O(1) space."


def test_parse_response_blocks_handles_streaming_unclosed_fence_and_multiple_langs() -> None:
    streaming = "Checking:\n```py\ndef hello():\n    return 'hi'"
    segs = parse_response_blocks(streaming)
    assert len(segs) == 2
    assert segs[0].kind == "prose"
    assert segs[1].kind == "code"
    assert segs[1].language == "Python"
    assert segs[1].closed is False
    assert segs[1].text == "def hello():\n    return 'hi'"

    tilde = "~~~ps1\nGet-Process\n~~~"
    t_segs = parse_response_blocks(tilde)
    assert len(t_segs) == 1
    assert t_segs[0].language == "PowerShell"
    assert t_segs[0].text == "Get-Process"


def test_normalize_language_label_and_prose_html_escaping() -> None:
    assert normalize_language_label("cpp") == "C++"
    assert normalize_language_label("py") == "Python"
    assert normalize_language_label("") == "Code"

    rendered = markdown_prose_to_html("**Bold** `<script>` and *italic*")
    assert "<b>Bold</b>" in rendered
    assert "<i>italic</i>" in rendered
    assert "&lt;script&gt;" in rendered
