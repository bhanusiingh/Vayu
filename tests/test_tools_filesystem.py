"""Unit tests for Windows filesystem, browser, and system tools (strictly inside tmp_path)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vayu.tools import browser, build_default_registry, filesystem, system


@pytest.fixture()
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect `Path.home()` to `tmp_path` so real user folders are never touched."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


def test_alias_resolution_uses_user_home(isolated_home: Path) -> None:
    assert filesystem.resolve_user_path("desktop") == (isolated_home / "Desktop").resolve(strict=False)
    assert filesystem.resolve_user_path("desktop/notes.txt") == (
        isolated_home / "Desktop" / "notes.txt"
    ).resolve(strict=False)
    assert filesystem.resolve_user_path("~/Downloads/test.txt") == (
        isolated_home / "Downloads" / "test.txt"
    ).resolve(strict=False)
    assert filesystem.resolve_user_path("projects") == Path(r"C:\Projects").resolve(strict=False)


def test_create_write_append_read_and_overwrite_guard(isolated_home: Path) -> None:
    res1 = filesystem.create_and_write_file("desktop/sub/notes.txt", "line 1\n")
    target = isolated_home / "Desktop" / "sub" / "notes.txt"
    assert "Created" in res1
    assert target.read_text(encoding="utf-8") == "line 1\n"

    # Overwrite blocked by default
    res_dup = filesystem.create_and_write_file("desktop/sub/notes.txt", "new text", overwrite=False)
    assert "already exists" in res_dup.lower()
    assert "overwrite=True" in res_dup
    assert target.read_text(encoding="utf-8") == "line 1\n"

    # Explicit overwrite succeeds
    res_over = filesystem.create_and_write_file("desktop/sub/notes.txt", "replaced\n", overwrite=True)
    assert "Overwrote" in res_over
    assert target.read_text(encoding="utf-8") == "replaced\n"

    # Append and read
    res_app = filesystem.append_to_file("desktop/sub/notes.txt", "line 2\n")
    assert "Appended" in res_app
    assert filesystem.read_file("desktop/sub/notes.txt") == "replaced\nline 2\n"
    assert filesystem.read_file("desktop/sub/notes.txt", max_chars=8).endswith("...[truncated]")


def test_list_directory_lists_folders_and_files(isolated_home: Path) -> None:
    (isolated_home / "Downloads" / "folder_a").mkdir(parents=True)
    (isolated_home / "Downloads" / "b.txt").write_text("abc", encoding="utf-8")

    listing = filesystem.list_directory("downloads", max_items=10)
    assert "[DIR]  folder_a" in listing
    assert "[FILE] b.txt (3 bytes)" in listing


@pytest.mark.parametrize(
    "protected",
    [
        r"C:\Windows\System32\vayu_test.txt",
        r"C:\Program Files\vayu_test.txt",
        r"C:\Program Files (x86)\vayu_test.txt",
        r"C:\ProgramData\vayu_test.txt",
        r"C:\Projects\..\Windows\vayu_test.txt",
    ],
)
def test_protected_windows_paths_are_blocked(protected: str, isolated_home: Path) -> None:
    write_msg = filesystem.create_and_write_file(protected, "nope")
    append_msg = filesystem.append_to_file(protected, "nope")
    del_msg = filesystem.delete_path(protected)

    assert write_msg.startswith("Blocked:")
    assert append_msg.startswith("Blocked:")
    assert del_msg.startswith("Blocked:")


def test_delete_path_uses_send2trash_and_requires_confirmation(
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = build_default_registry()
    assert registry.requires_confirmation("delete_path") is True
    assert registry.requires_confirmation("create_and_write_file") is False

    target = isolated_home / "Desktop" / "trash_me.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("bye", encoding="utf-8")

    mock_trash = MagicMock()
    monkeypatch.setattr(filesystem, "send2trash", mock_trash)

    msg = filesystem.delete_path("desktop/trash_me.txt")
    assert "Moved to Recycle Bin" in msg
    mock_trash.assert_called_once_with(str(target.resolve()))


def test_browser_normalization_and_search_encoding(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(browser, "find_active_browser_window", lambda *a, **kw: None)
    monkeypatch.setattr(browser.webbrowser, "open", lambda u: opened.append(u) or True)

    assert "https://www.youtube.com" in browser.open_website("youtube")
    assert "https://github.com/openai" in browser.open_website("github.com/openai")
    browser.search_web("c++ binary search", engine="youtube")
    assert opened[-1] == "https://www.youtube.com/results?search_query=c%2B%2B+binary+search"


def test_system_tools_allowlist_and_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    blocked = system.open_app("rm -rf /")
    assert blocked.startswith("Blocked:")

    launched: list[list[str]] = []
    monkeypatch.setattr(system, "_resolve_app_executable", lambda name: f"C:\\Fake\\{name}.exe")
    monkeypatch.setattr(system.subprocess, "Popen", lambda cmd, **kw: launched.append(cmd))

    res = system.open_app("Notepad")
    assert "Opened app: notepad" == res
    assert launched == [["C:\\Fake\\notepad.exe"]]

    info = system.get_system_info(cpu_interval=0.0)
    assert "CPU:" in info and "RAM:" in info
    assert len(system.get_current_time()) > 5
