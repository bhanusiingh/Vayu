"""Lazy, thread-safe, idle-auto-closing Playwright BrowserController for Vayu."""

from __future__ import annotations

import atexit
import concurrent.futures
import logging
import queue
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

_LOGGER = logging.getLogger(__name__)

SUPPORTED_CONTROL_ACTIONS = frozenset(
    {
        "pause",
        "play",
        "resume",
        "mute",
        "unmute",
        "fullscreen",
        "scroll_down",
        "scroll_up",
        "back",
        "forward",
        "reload",
        "close",
    }
)


@dataclass
class _WorkerTask:
    fn: Callable[[], Any]
    future: concurrent.futures.Future[Any]


class BrowserController:
    """Owns a lazy Playwright Chromium persistent context inside one dedicated worker thread."""

    def __init__(
        self,
        *,
        profile_dir: str | Path = ".vayu_browser_profile",
        idle_timeout_sec: float = 300.0,
        headless: bool = False,
        nav_timeout_ms: int = 15000,
        playwright_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.profile_dir = Path(profile_dir)
        self.idle_timeout_sec = max(0.05, float(idle_timeout_sec))
        self.headless = bool(headless)
        self.nav_timeout_ms = max(1000, int(nav_timeout_ms))
        self._playwright_factory = playwright_factory

        self._queue: queue.Queue[_WorkerTask | None] = queue.Queue()
        self._worker_lock = threading.Lock()
        self._worker_thread: threading.Thread | None = None
        self._shutdown_requested = False

        # Owned strictly by the worker thread
        self._playwright: Any | None = None
        self._context: Any | None = None
        self._page: Any | None = None
        self._last_activity_at: float = 0.0

        self_ref = weakref.ref(self)
        atexit.register(lambda: (inst := self_ref()) is not None and inst.close())

    @property
    def is_running(self) -> bool:
        """Return True if a Chromium browser context is currently active."""
        return self._context is not None

    @property
    def worker_alive(self) -> bool:
        """Return True if the dedicated Playwright worker thread is alive."""
        return self._worker_thread is not None and self._worker_thread.is_alive()

    def play_youtube(self, query: str) -> dict[str, Any]:
        """Search YouTube for `query`, dismiss consent banners if present, and play first video."""
        cleaned = query.strip()
        if not cleaned:
            return {"success": False, "error": "YouTube query cannot be empty."}
        return self._submit(lambda: self._play_youtube_impl(cleaned))

    def control(self, action: str) -> str:
        """Execute a media or navigation action (`pause`, `play`, `mute`, `scroll_down`, `close`, etc.)."""
        key = " ".join(action.strip().lower().replace("-", "_").split())
        alias_map = {
            "unpause": "play",
            "scroll down": "scroll_down",
            "scroll up": "scroll_up",
            "go back": "back",
            "go forward": "forward",
            "refresh": "reload",
        }
        canonical = alias_map.get(key, key)
        if canonical not in SUPPORTED_CONTROL_ACTIONS:
            supported = ", ".join(sorted(SUPPORTED_CONTROL_ACTIONS))
            return f"Error: Unsupported browser control action '{action}'. Supported: {supported}."

        if canonical == "close":
            if not self.is_running and not self.worker_alive:
                return "Vayu browser is not currently open."
            self.close()
            return "Closed Vayu browser."

        if not self.is_running:
            return "No active Vayu browser session is open to control."

        return self._submit(lambda: self._control_impl(canonical))

    def get_active_page_text(self, max_chars: int = 8000) -> dict[str, Any]:
        """Extract visible title, URL, and text from the active Vayu browser tab."""
        if not self.is_running:
            return {"success": False, "error": "No active Vayu browser page is open."}
        return self._submit(lambda: self._extract_current_page(max_chars=max_chars))

    def fetch_page_text(self, url: str, max_chars: int = 8000) -> dict[str, Any]:
        """Navigate Playwright to `url` and extract rendered visible text (JS-wall fallback)."""
        return self._submit(lambda: self._fetch_url_impl(url, max_chars=max_chars))

    def close(self) -> None:
        """Close any active Chromium context and stop the Playwright worker thread."""
        with self._worker_lock:
            thread = self._worker_thread
            if thread is None or not thread.is_alive():
                self._cleanup_browser_resources()
                return
            self._shutdown_requested = True
            self._queue.put(None)

        thread.join(timeout=5.0)
        with self._worker_lock:
            self._worker_thread = None

    def _ensure_worker(self) -> None:
        with self._worker_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return
            self._shutdown_requested = False
            self._worker_thread = threading.Thread(
                target=self._worker_loop,
                name="vayu-playwright-worker",
                daemon=True,
            )
            self._worker_thread.start()

    def _submit(self, fn: Callable[[], Any]) -> Any:
        self._ensure_worker()
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._queue.put(_WorkerTask(fn=fn, future=fut))
        timeout_sec = max(30.0, (self.nav_timeout_ms / 1000.0) * 3.0)
        return fut.result(timeout=timeout_sec)

    def _worker_loop(self) -> None:
        poll_interval = min(1.0, max(0.05, self.idle_timeout_sec / 4.0))
        try:
            while not self._shutdown_requested:
                try:
                    item = self._queue.get(timeout=poll_interval)
                except queue.Empty:
                    if (
                        self._context is not None
                        and (time.monotonic() - self._last_activity_at) >= self.idle_timeout_sec
                    ):
                        _LOGGER.info("Closing idle Playwright browser after %.1fs.", self.idle_timeout_sec)
                        self._cleanup_browser_resources()
                    continue

                if item is None:
                    self._queue.task_done()
                    break

                try:
                    result = item.fn()
                    self._last_activity_at = time.monotonic()
                    if not item.future.done():
                        item.future.set_result(result)
                except Exception as exc:
                    self._last_activity_at = time.monotonic()
                    if not item.future.done():
                        item.future.set_exception(exc)
                finally:
                    self._queue.task_done()
        finally:
            self._cleanup_browser_resources()

    def _ensure_page(self) -> Any:
        if self._context is None:
            if self._playwright_factory is not None:
                self._playwright = self._playwright_factory()
            else:
                from playwright.sync_api import sync_playwright

                self._playwright = sync_playwright().start()

            self.profile_dir.mkdir(parents=True, exist_ok=True)
            self._context = self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=self.headless,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
            )
            self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
            self._page.set_default_timeout(self.nav_timeout_ms)
        elif self._page is None or getattr(self._page, "is_closed", lambda: False)():
            self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
            self._page.set_default_timeout(self.nav_timeout_ms)

        self._last_activity_at = time.monotonic()
        return self._page

    def _cleanup_browser_resources(self) -> None:
        if self._context is not None:
            try:
                self._context.close()
            except Exception:
                pass
            self._context = None
            self._page = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def _dismiss_youtube_consent(self, page: Any) -> None:
        for selector in (
            'button:has-text("Accept all")',
            'button:has-text("Reject all")',
            'button:has-text("I agree")',
            'button[aria-label*="Accept"]',
        ):
            try:
                loc = page.locator(selector).first
                if loc.is_visible(timeout=400):
                    loc.click(timeout=1000)
                    return
            except Exception:
                continue

    def _play_youtube_impl(self, query: str) -> dict[str, Any]:
        page = self._ensure_page()
        search_url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
        page.goto(search_url, wait_until="domcontentloaded")
        self._dismiss_youtube_consent(page)

        video_link = page.locator('a#video-title[href*="/watch?v="]').first
        video_link.wait_for(state="visible", timeout=self.nav_timeout_ms)
        href = video_link.get_attribute("href") or ""
        title_attr = (video_link.get_attribute("title") or video_link.inner_text() or "").strip()

        try:
            video_link.click()
        except Exception:
            if href:
                target = href if href.startswith("http") else f"https://www.youtube.com{href}"
                page.goto(target, wait_until="domcontentloaded")

        try:
            page.wait_for_url("**/watch?v=*", timeout=min(8000, self.nav_timeout_ms))
        except Exception:
            if href and "/watch?v=" not in (page.url or ""):
                target = href if href.startswith("http") else f"https://www.youtube.com{href}"
                page.goto(target, wait_until="domcontentloaded")

        # Skip ad button if immediately shown and start HTML5 video playback
        for skip_sel in ("button.ytp-skip-ad-button", "button.ytp-ad-skip-button"):
            try:
                skip_btn = page.locator(skip_sel).first
                if skip_btn.is_visible(timeout=500):
                    skip_btn.click(timeout=1000)
                    break
            except Exception:
                pass

        try:
            page.evaluate("() => { const v = document.querySelector('video'); if (v && v.paused) v.play().catch(() => {}); }")
        except Exception:
            pass

        final_title = title_attr or (page.title() or "").replace(" - YouTube", "").strip()
        return {
            "success": True,
            "status": "playing",
            "title": final_title,
            "url": page.url,
            "query": query,
        }

    def _control_impl(self, action: str) -> str:
        page = self._ensure_page()

        if action == "pause":
            handled = page.evaluate(
                "() => { const v = document.querySelector('video'); if (!v) return false; v.pause(); return true; }"
            )
            if not handled:
                page.keyboard.press("k")
            return "Paused video."

        if action in ("play", "resume"):
            handled = page.evaluate(
                "() => { const v = document.querySelector('video'); if (!v) return false; v.play().catch(() => {}); return true; }"
            )
            if not handled:
                page.keyboard.press("k")
            return "Resumed video playback."

        if action == "mute":
            handled = page.evaluate(
                "() => { const v = document.querySelector('video'); if (!v) return false; v.muted = true; return true; }"
            )
            if not handled:
                page.keyboard.press("m")
            return "Muted video."

        if action == "unmute":
            handled = page.evaluate(
                "() => { const v = document.querySelector('video'); if (!v) return false; v.muted = false; return true; }"
            )
            if not handled:
                page.keyboard.press("m")
            return "Unmuted video."

        if action == "fullscreen":
            try:
                btn = page.locator("button.ytp-fullscreen-button").first
                if btn.is_visible(timeout=500):
                    btn.click(timeout=1000)
                    return "Toggled fullscreen."
            except Exception:
                pass
            page.keyboard.press("f")
            return "Toggled fullscreen."

        if action == "scroll_down":
            page.evaluate("() => window.scrollBy(0, 600)")
            return "Scrolled down."

        if action == "scroll_up":
            page.evaluate("() => window.scrollBy(0, -600)")
            return "Scrolled up."

        if action == "back":
            page.go_back()
            return f"Navigated back to {page.url}."

        if action == "forward":
            page.go_forward()
            return f"Navigated forward to {page.url}."

        if action == "reload":
            page.reload()
            return f"Reloaded {page.url}."

        return f"Executed browser action: {action}."

    def _extract_current_page(self, *, max_chars: int = 8000) -> dict[str, Any]:
        page = self._ensure_page()
        title = (page.title() or "").strip()
        url = page.url or ""
        text = page.evaluate(
            "() => { const el = document.querySelector('article, main') || document.body; return el ? el.innerText : ''; }"
        )
        cleaned = " ".join(str(text or "").split())
        if len(cleaned) > max_chars:
            cleaned = cleaned[:max_chars] + "\n...[truncated]"
        return {
            "success": True,
            "url": url,
            "title": title,
            "content": cleaned,
            "source": "playwright",
        }

    def _fetch_url_impl(self, url: str, *, max_chars: int = 8000) -> dict[str, Any]:
        page = self._ensure_page()
        page.goto(url, wait_until="domcontentloaded")
        return self._extract_current_page(max_chars=max_chars)
