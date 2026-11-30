"""Unit tests for the sub-50ms Fast-Path Router (`vayu.core.fast_path`)."""

from __future__ import annotations

import time

import pytest

from vayu.core.fast_path import FastPathRouter


@pytest.mark.parametrize(
    ("prompt", "expected_tool", "expected_args"),
    [
        ("open downloads", "open_folder", {"folder_path": "downloads"}),
        ("Open Desktop folder", "open_folder", {"folder_path": "desktop"}),
        ("bhai documents kholo", "open_folder", {"folder_path": "documents"}),
        ("projects khol do", "open_folder", {"folder_path": "projects"}),
        (r"open C:\Projects", "open_folder", {"folder_path": r"C:\Projects"}),
        ("open youtube", "open_website", {"url": "youtube"}),
        ("youtube kholo", "open_website", {"url": "youtube"}),
        ("open github", "open_website", {"url": "github"}),
        ("open gmail", "open_website", {"url": "gmail"}),
        ("open google", "open_website", {"url": "google"}),
        ("open whatsapp", "open_website", {"url": "whatsapp"}),
        ("open docs.python.org", "open_website", {"url": "docs.python.org"}),
        (
            "search youtube for lofi beats",
            "search_web",
            {"query": "lofi beats", "engine": "youtube"},
        ),
        (
            "search google for pydantic settings",
            "search_web",
            {"query": "pydantic settings", "engine": "google"},
        ),
        (
            "youtube par python tutorial search karo",
            "search_web",
            {"query": "python tutorial", "engine": "youtube"},
        ),
        ("open notepad", "open_app", {"app_name": "notepad"}),
        ("open calculator", "open_app", {"app_name": "calculator"}),
        ("open vs code", "open_app", {"app_name": "vs code"}),
        ("vs code kholo", "open_app", {"app_name": "vs code"}),
        ("open terminal", "open_app", {"app_name": "terminal"}),
        ("open explorer", "open_app", {"app_name": "explorer"}),
        ("open task manager", "open_app", {"app_name": "task manager"}),
        ("open settings", "open_app", {"app_name": "settings"}),
        ("open paint", "open_app", {"app_name": "paint"}),
        ("open brave", "open_app", {"app_name": "brave"}),
        ("open chrome", "open_app", {"app_name": "chrome"}),
        ("open edge", "open_app", {"app_name": "edge"}),
        ("what time is it", "get_current_time", {}),
        ("time kya hua", "get_current_time", {}),
        ("battery status", "get_system_info", {}),
        ("system stats", "get_system_info", {}),
    ],
)
def test_fast_path_matches_single_intent_commands(
    prompt: str,
    expected_tool: str,
    expected_args: dict,
) -> None:
    router = FastPathRouter()
    t0 = time.perf_counter()
    match = router.match(prompt)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert match is not None, f"Expected fast-path match for: {prompt!r}"
    assert match.tool_name == expected_tool
    assert match.arguments == expected_args
    assert elapsed_ms < 50.0


@pytest.mark.parametrize(
    "prompt",
    [
        "create notes.txt and open youtube",
        "open downloads and documents",
        "open notepad then open calculator",
        "open youtube, github",
        "youtube kholo aur songs likho",
        "notepad kholo fir calculator",
        "create a file on desktop",
        "write a cpp binary search",
        "make a todo list",
        "append hello to desktop/notes.txt",
        "read desktop/notes.txt",
        "delete desktop/old.txt",
        "explain how binary search works",
        "code dijkstra algorithm",
        "open notes.txt",
        "search youtube for c++ and python",
        "also open github",
        "",
        "   ",
    ],
)
def test_fast_path_defers_multistep_and_generative_prompts(prompt: str) -> None:
    router = FastPathRouter()
    assert router.match(prompt) is None
