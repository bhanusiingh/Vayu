"""Unit tests for `vayu.tools.browser_controller` (lazy launch, thread affinity, idle shutdown, actions)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

from vayu.tools.browser_controller import BrowserController


class _FakeLocator:
    def __init__(self, page: _FakePage, selector: str) -> None:
        self._page = page
        self._selector = selector

    @property
    def first(self) -> _FakeLocator:
        return self

    def is_visible(self, timeout: int = 400) -> bool:
        return False

    def wait_for(self, state: str = "visible", timeout: int = 5000) -> None:
        pass

    def get_attribute(self, name: str) -> str | None:
        if name == "href":
            return "/watch?v=dQw4w9WgXcQ"
        if name == "title":
            return "Lofi Hip Hop Beats"
        return None

    def inner_text(self) -> str:
        return "Lofi Hip Hop Beats"

    def click(self, timeout: int = 1000) -> None:
        self._page.url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        self._page._title = "Lofi Hip Hop Beats - YouTube"


class _FakePage:
    def __init__(self, thread_ids: list[int]) -> None:
        self._thread_ids = thread_ids
        self.url = "about:blank"
        self._title = ""
        self.keyboard = SimpleNamespace(press=lambda k: self.pressed.append(k))
        self.pressed: list[str] = []
        self.evaluated: list[str] = []
        self.navigated: list[str] = []

    def set_default_timeout(self, ms: int) -> None:
        pass

    def is_closed(self) -> bool:
        return False

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self._thread_ids.append(threading.get_ident())
        self.navigated.append(url)
        self.url = url

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)

    def wait_for_url(self, pattern: str, timeout: int = 5000) -> None:
        pass

    def evaluate(self, script: str):
        self._thread_ids.append(threading.get_ident())
        self.evaluated.append(script)
        if "innerText" in script:
            return "Sample page text"
        return True

    def title(self) -> str:
        return self._title

    def go_back(self) -> None:
        self.url = "https://www.youtube.com/"

    def go_forward(self) -> None:
        self.url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def reload(self) -> None:
        pass


class _FakeContext:
    def __init__(self, page: _FakePage, state: dict) -> None:
        self.pages = [page]
        self._state = state

    def new_page(self) -> _FakePage:
        return self.pages[0]

    def close(self) -> None:
        self._state["context_closed"] += 1


class _FakePlaywright:
    def __init__(self, state: dict) -> None:
        self._state = state
        self.chromium = SimpleNamespace(launch_persistent_context=self._launch)

    def _launch(self, **kwargs) -> _FakeContext:
        self._state["launches"] += 1
        self._state["worker_threads"].append(threading.get_ident())
        page = _FakePage(self._state["worker_threads"])
        return _FakeContext(page, self._state)

    def stop(self) -> None:
        self._state["pw_stopped"] += 1


def test_browser_controller_is_lazy_and_single_threaded(tmp_path: Path) -> None:
    state = {"launches": 0, "context_closed": 0, "pw_stopped": 0, "worker_threads": []}
    controller = BrowserController(
        profile_dir=tmp_path / "profile",
        idle_timeout_sec=60.0,
        playwright_factory=lambda: _FakePlaywright(state),
    )

    try:
        # Lazy: not running at startup
        assert controller.is_running is False
        assert controller.worker_alive is False
        assert controller.control("close") == "Vayu browser is not currently open."
        assert controller.control("pause") == "No active Vayu browser session is open to control."
        assert state["launches"] == 0

        res = controller.play_youtube("lofi beats")
        assert res["success"] is True
        assert res["title"] == "Lofi Hip Hop Beats"
        assert "watch?v=dQw4w9WgXcQ" in res["url"]
        assert controller.is_running is True
        assert state["launches"] == 1

        # All Playwright calls happened on one dedicated worker thread (not caller thread)
        caller_tid = threading.get_ident()
        assert len(set(state["worker_threads"])) == 1
        assert state["worker_threads"][0] != caller_tid

        assert controller.control("pause") == "Paused video."
        assert controller.control("play") == "Resumed video playback."
        assert controller.control("mute") == "Muted video."
        assert controller.control("scroll_down") == "Scrolled down."
        assert "Unsupported" in controller.control("fly_to_mars")

        page_info = controller.get_active_page_text()
        assert page_info["success"] is True
        assert page_info["content"] == "Sample page text"
    finally:
        controller.close()

    assert controller.is_running is False
    assert state["context_closed"] == 1
    assert state["pw_stopped"] == 1


def test_browser_controller_idle_auto_shutdown(tmp_path: Path) -> None:
    state = {"launches": 0, "context_closed": 0, "pw_stopped": 0, "worker_threads": []}
    controller = BrowserController(
        profile_dir=tmp_path / "profile",
        idle_timeout_sec=0.12,
        playwright_factory=lambda: _FakePlaywright(state),
    )

    try:
        controller.play_youtube("ambient music")
        assert controller.is_running is True

        # Wait past idle_timeout_sec so worker automatically closes Chromium
        deadline = time.monotonic() + 2.0
        while controller.is_running and time.monotonic() < deadline:
            time.sleep(0.05)

        assert controller.is_running is False
        assert state["context_closed"] >= 1
    finally:
        controller.close()
