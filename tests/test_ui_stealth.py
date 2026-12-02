"""Unit tests for Phase 7.5 Ring-3 Win32 stealth, Error-8 recovery, and .exe packager."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

PySide6 = pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from vayu.ui.stealth import (  # noqa: E402
    DWMWCP_ROUND,
    DWMWA_WINDOW_CORNER_PREFERENCE,
    ERROR_NOT_ENOUGH_MEMORY,
    HWND_TOPMOST,
    LWA_ALPHA,
    SWP_NOACTIVATE,
    SWP_NOMOVE,
    SWP_NOSIZE,
    WDA_EXCLUDEFROMCAPTURE,
    WDA_NONE,
    WS_EX_APPWINDOW,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    apply_capture_exclusion,
    apply_stealth_to_widget,
    apply_stealth_window_styles,
    enforce_topmost,
    is_stealth_supported,
)


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance()
    if app is None:
        app = QApplication(["vayu-stealth-test", "-platform", "offscreen"])
    yield app


class _MockUser32:
    """Fake user32 DLL recording Win32 stealth/style calls cleanly on offscreen/unit runs."""

    def __init__(self, *, initial_exstyle: int = WS_EX_APPWINDOW, fail_error8_once: bool = False):
        self.exstyle = initial_exstyle
        self.owner = 0
        self.affinity = WDA_NONE
        self.fail_error8_once = fail_error8_once
        self.mock_last_error = 0
        self.alpha_calls: list[tuple[int, int, int, int]] = []
        self.set_window_pos_calls: list[tuple[int, int, int, int, int, int, int]] = []
        self.set_affinity_calls: list[int] = []

    def SetWindowDisplayAffinity(self, hwnd: Any, affinity: Any) -> bool:
        val = int(getattr(affinity, "value", affinity))
        self.set_affinity_calls.append(val)
        if self.fail_error8_once and val == WDA_EXCLUDEFROMCAPTURE:
            self.fail_error8_once = False
            self.mock_last_error = ERROR_NOT_ENOUGH_MEMORY
            return False
        self.mock_last_error = 0
        self.affinity = val
        return True

    def GetWindowDisplayAffinity(self, hwnd: Any, out_ptr: Any) -> bool:
        # ctypes.byref(c_ulong) exposes `_obj`
        target = getattr(out_ptr, "_obj", out_ptr)
        target.value = self.affinity
        return True

    def GetWindowLongPtrW(self, hwnd: Any, index: int) -> int:
        return self.exstyle if index == -20 else self.owner

    def SetWindowLongPtrW(self, hwnd: Any, index: int, value: int) -> int:
        prev = self.exstyle if index == -20 else self.owner
        if index == -20:
            self.exstyle = int(value)
        else:
            self.owner = int(value)
        return prev

    def SetLayeredWindowAttributes(self, hwnd: Any, crKey: int, alpha: Any, flags: Any) -> bool:
        a = int(getattr(alpha, "value", alpha))
        f = int(getattr(flags, "value", flags))
        self.alpha_calls.append((int(getattr(hwnd, "value", hwnd) or 0), crKey, a, f))
        return True

    def SetWindowPos(self, hwnd: Any, after: Any, x: int, y: int, cx: int, cy: int, flags: int) -> bool:
        h = int(getattr(hwnd, "value", hwnd) or 0)
        a = int(getattr(after, "value", after) or 0)
        self.set_window_pos_calls.append((h, a, x, y, cx, cy, int(flags)))
        return True


class _MockDwmapi:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def DwmSetWindowAttribute(self, hwnd: Any, attr: Any, val_ptr: Any, size: Any) -> int:
        a = int(getattr(attr, "value", attr))
        val_obj = getattr(val_ptr, "_obj", val_ptr)
        v = int(getattr(val_obj, "value", val_obj))
        self.calls.append((a, v))
        return 0


def test_is_stealth_supported_gating() -> None:
    assert is_stealth_supported(platform="win32", qt_platform="windows") is True
    assert is_stealth_supported(platform="win32", qt_platform="offscreen") is False
    assert is_stealth_supported(platform="linux", qt_platform="") is False


def test_apply_capture_exclusion_success_and_offscreen_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_u32 = _MockUser32()
    res_on = apply_capture_exclusion(101, exclude=True, user32=mock_u32, force_run=True)
    assert res_on.applied is True
    assert res_on.affinity == WDA_EXCLUDEFROMCAPTURE
    assert res_on.fallback_needed is False

    res_off = apply_capture_exclusion(101, exclude=False, user32=mock_u32, force_run=True)
    assert res_off.applied is True
    assert res_off.affinity == WDA_NONE

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    noop = apply_capture_exclusion(101, exclude=True)
    assert noop.applied is False
    assert noop.affinity == 0
    assert noop.fallback_needed is False


def test_error8_recovery_disables_translucent_applies_dwm_round_and_retries(qt_app: Any) -> None:
    widget = QWidget()
    widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    _ = widget.winId()

    mock_u32 = _MockUser32(fail_error8_once=True)
    mock_dwm = _MockDwmapi()

    res = apply_stealth_to_widget(
        widget,
        exclude_capture=True,
        click_through=False,
        no_activate=True,
        opacity=0.96,
        user32=mock_u32,
        dwmapi=mock_dwm,
        force_run=True,
    )

    assert res.applied is True
    assert res.affinity == WDA_EXCLUDEFROMCAPTURE
    assert len(mock_u32.set_affinity_calls) == 2
    assert widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is False
    assert widget.property("opaque_fallback") == "true"
    assert (DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND) in mock_dwm.calls
    assert len(mock_u32.alpha_calls) == 1
    assert mock_u32.alpha_calls[0][2] == round(0.96 * 255)
    assert mock_u32.alpha_calls[0][3] == LWA_ALPHA
    assert mock_u32.exstyle & WS_EX_NOACTIVATE


def test_apply_stealth_window_styles_and_enforce_topmost() -> None:
    mock_u32 = _MockUser32(initial_exstyle=WS_EX_APPWINDOW)
    style = apply_stealth_window_styles(
        999,
        click_through=True,
        no_activate=True,
        user32=mock_u32,
        force_run=True,
    )
    assert style & WS_EX_TOOLWINDOW
    assert style & WS_EX_TOPMOST
    assert style & WS_EX_LAYERED
    assert style & WS_EX_TRANSPARENT
    assert style & WS_EX_NOACTIVATE
    assert not (style & WS_EX_APPWINDOW)

    style2 = apply_stealth_window_styles(
        999,
        click_through=False,
        no_activate=False,
        user32=mock_u32,
        force_run=True,
    )
    assert not (style2 & WS_EX_TRANSPARENT)
    assert not (style2 & WS_EX_NOACTIVATE)

    assert enforce_topmost(999, no_activate=True, user32=mock_u32, force_run=True) is True
    last_topmost = mock_u32.set_window_pos_calls[-1]
    import ctypes

    assert ctypes.c_ssize_t(last_topmost[1]).value == HWND_TOPMOST
    assert (last_topmost[6] & (SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)) == (
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
    )


def test_build_exe_commands_version_info_and_missing_compiler(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "build_exe.py"
    spec = importlib.util.spec_from_file_location("vayu_build_exe", script_path)
    assert spec is not None and spec.loader is not None
    build_exe = importlib.util.module_from_spec(spec)
    sys.modules["vayu_build_exe"] = build_exe
    spec.loader.exec_module(build_exe)

    ver_text = build_exe.render_version_info_resource(
        name="DesktopHost",
        description="Windows Desktop Utility Service",
        company="Local Workstation",
    )
    assert "VSVersionInfo(" in ver_text
    assert "'DesktopHost.exe'" in ver_text
    assert "'Windows Desktop Utility Service'" in ver_text

    icon_path = build_exe.generate_vayu_icon(tmp_path / "vayu.ico")
    assert icon_path.is_file()
    from PIL import Image

    with Image.open(icon_path) as ico:
        assert ico.format == "ICO"
        assert {16, 32, 48, 64, 256}.issubset({sz[0] for sz in ico.info.get("sizes", set())})

    pyi_cmd = build_exe.build_pyinstaller_command(
        entrypoint=Path("src/vayu/__main__.py"),
        name="DesktopHost",
        version_file=tmp_path / "ver.txt",
        dist_dir=tmp_path / "dist",
        work_dir=tmp_path / "build",
        icon_file=icon_path,
        onefile=True,
    )
    assert "--noconsole" in pyi_cmd
    assert "--onefile" in pyi_cmd
    assert "DesktopHost" in pyi_cmd
    assert "--version-file" in pyi_cmd
    assert "--icon" in pyi_cmd
    assert str(icon_path) in pyi_cmd
    assert "--collect-data" in pyi_cmd
    assert "piper" in pyi_cmd
    assert "faster_whisper" in pyi_cmd
    assert "--collect-binaries" in pyi_cmd
    assert "onnxruntime" in pyi_cmd

    nui_cmd = build_exe.build_nuitka_command(
        entrypoint=Path("src/vayu/__main__.py"),
        name="DesktopHost",
        description="Windows Desktop Utility Service",
        company="Local Workstation",
        dist_dir=tmp_path / "dist",
        work_dir=tmp_path / "build",
        icon_file=icon_path,
        onefile=True,
    )
    assert "--windows-console-mode=disable" in nui_cmd
    assert "--enable-plugin=pyside6" in nui_cmd
    assert "--output-filename=DesktopHost.exe" in nui_cmd
    assert f"--windows-icon-from-ico={icon_path}" in nui_cmd
    assert "--onefile" in nui_cmd

    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)
    exit_code = build_exe.main(
        [
            "--compiler",
            "pyinstaller",
            "--output-dir",
            str(tmp_path / "dist"),
            "--build-dir",
            str(tmp_path / "build"),
        ]
    )
    assert exit_code == 1
    out = capsys.readouterr().out
    assert "pip.exe install pyinstaller" in out
