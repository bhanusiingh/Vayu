"""Unit tests for the Hardened System File Deletion Shield (`vayu.tools.safety`)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vayu.config import Settings
from vayu.core.agent import VayuAgent
from vayu.core.brain import VayuBrain
from vayu.tools import build_default_registry, filesystem, safety


@pytest.fixture()
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    return tmp_path


@pytest.mark.parametrize(
    "blocked_path",
    [
        r"C:\\",
        r"D:\\",
        r"C:\Windows\notepad.exe",
        r"C:\Windows\System32",
        r"C:\Program Files\MyApp\app.exe",
        r"C:\Program Files (x86)\Legacy\app.exe",
        r"C:\ProgramData\Microsoft\something",
        r"C:\Recovery\WindowsRE",
        r"C:\Boot\BCD",
        r"C:\PerfLogs\log.txt",
        r"C:\$Recycle.Bin\item",
        r"C:\System Volume Information\data",
        r"C:\Drivers\audio.txt",
        r"C:\Intel\logs",
        r"C:\NVIDIA\DisplayDriver",
        r"C:\AMD\Chipset",
        r"C:\MSOCache\All Users",
        r"C:\Users",
        r"C:\Projects",
        r"C:\Projects\Vayu",
        r"C:\Projects\Vayu\src\vayu\__main__.py",
    ],
)
def test_hard_blocks_os_roots_and_vayu_repo(blocked_path: str, isolated_home: Path) -> None:
    safe, reason = safety.validate_safe_to_delete(Path(blocked_path))
    assert safe is False
    assert reason.startswith("Blocked:")


def test_hard_blocks_home_top_level_folders_and_sensitive_dirs(isolated_home: Path) -> None:
    for rel in (
        ".",
        "Desktop",
        "Documents",
        "Downloads",
        "Pictures",
        "Videos",
        "Music",
        "OneDrive",
        "Projects",
        "AppData",
        "AppData/Local/foo.txt",
        "AppData/Roaming/bar.txt",
        ".ssh/id_rsa",
        ".gnupg/secring.gpg",
        ".aws/credentials",
        ".kube/config",
        "Desktop/../AppData/Local/foo.txt",
        "repo/.git",
        "repo/.venv",
    ):
        candidate = isolated_home / rel
        safe, reason = safety.validate_safe_to_delete(candidate)
        assert safe is False, f"Expected hard block for {candidate}"
        assert reason.startswith("Blocked:")

    # Traversal from Desktop into C:\Windows
    traversal = Path(r"C:\Users\bhanu\Desktop\..\..\..\Windows\foo.txt")
    safe_trav, reason_trav = safety.validate_safe_to_delete(traversal)
    assert safe_trav is False
    assert reason_trav.startswith("Blocked:")


@pytest.mark.parametrize(
    "filename",
    [
        "ntuser.dat",
        "pagefile.sys",
        "hiberfil.sys",
        "swapfile.sys",
        "bootmgr",
        "desktop.ini",
        "thumbs.db",
        "driver.sys",
        "device.drv",
        "kernel.dll",
        "bootx64.efi",
        "signed.cat",
        "en.mui",
        "ctrl.ocx",
        "panel.cpl",
        "services.msc",
        "settings.reg",
        "setup.inf",
    ],
)
def test_hard_blocks_protected_filenames_and_extensions_anywhere(
    isolated_home: Path,
    filename: str,
) -> None:
    candidate = isolated_home / "Desktop" / filename
    safe, reason = safety.validate_safe_to_delete(candidate)
    assert safe is False
    assert reason.startswith("Blocked:")


def test_hard_blocks_win32_system_and_reparse_attributes(
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    normal_file = isolated_home / "Desktop" / "normal.txt"
    normal_file.parent.mkdir(parents=True, exist_ok=True)
    normal_file.write_text("hi", encoding="utf-8")

    monkeypatch.setattr(safety, "get_win32_file_attributes", lambda p: safety.FILE_ATTRIBUTE_SYSTEM)
    safe_sys, reason_sys = safety.validate_safe_to_delete(normal_file)
    assert safe_sys is False
    assert "FILE_ATTRIBUTE_SYSTEM" in reason_sys

    monkeypatch.setattr(
        safety, "get_win32_file_attributes", lambda p: safety.FILE_ATTRIBUTE_REPARSE_POINT
    )
    safe_rep, reason_rep = safety.validate_safe_to_delete(normal_file)
    assert safe_rep is False
    assert "reparse point" in reason_rep


def test_allows_normal_user_files_and_folders_inside_desktop_and_downloads(
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(safety, "get_win32_file_attributes", lambda p: 0x20)  # ARCHIVE
    trash_mock = MagicMock()
    monkeypatch.setattr(filesystem, "send2trash", trash_mock)

    notes = isolated_home / "Desktop" / "notes.txt"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text("hello", encoding="utf-8")

    temp_dir = isolated_home / "Downloads" / "temp_folder"
    temp_dir.mkdir(parents=True, exist_ok=True)

    for target in (notes, temp_dir):
        safe, reason = safety.validate_safe_to_delete(target)
        assert safe is True, reason

    res = filesystem.delete_path("desktop/notes.txt")
    assert "Moved to Recycle Bin" in res
    trash_mock.assert_called_once_with(str(notes.resolve()))


def test_agent_rejects_blocked_delete_before_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_client = MagicMock()
    mock_client.chat.side_effect = [
        iter(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "delete_path", "arguments": {"path": r"C:\Windows\notepad.exe"}}}
                        ],
                    },
                    "done": False,
                },
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
        iter(
            [
                {"message": {"role": "assistant", "content": "Blocked for safety."}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 4, "eval_duration": 40_000_000},
            ]
        ),
    ]

    brain = VayuBrain(
        settings=Settings(_env_file=None, DEFAULT_THINK=False),
        client=mock_client,
    )
    agent = VayuAgent(brain=brain, registry=build_default_registry())
    confirm_spy = MagicMock(return_value=True)

    events = list(agent.run_turn("delete notepad.exe", confirm_callback=confirm_spy))
    confirm_spy.assert_not_called()

    tool_res = [e for e in events if e.type == "tool_result"][0].tool_result
    assert tool_res is not None
    assert tool_res.success is False
    assert "Blocked:" in tool_res.output
