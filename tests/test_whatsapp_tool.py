"""Unit tests for WhatsApp Web automation (`vayu.tools.whatsapp` + `BrowserController`)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from vayu.tools import build_default_registry
from vayu.tools.browser_controller import BrowserController
from vayu.tools.whatsapp import send_whatsapp_message


class _FakeWhatsAppElement:
    def __init__(
        self,
        page: _FakeWhatsAppPage,
        kind: str,
        *,
        title: str = "",
    ) -> None:
        self._page = page
        self._kind = kind
        self._title = title

    def click(self) -> None:
        self._page.clicks.append((self._kind, self._title))
        if self._kind == "chat":
            self._page.selected_chat = self._title
        elif self._kind == "send":
            self._page.sent = True

    def fill(self, text: str) -> None:
        if self._kind == "search":
            self._page.search_query = text
        elif self._kind == "composer":
            self._page.typed_chunks.append(text)

    def get_attribute(self, name: str) -> str | None:
        if name == "title":
            return self._title
        return None

    def inner_text(self) -> str:
        return self._title


class _FakeWhatsAppLocator:
    def __init__(self, page: _FakeWhatsAppPage, selector: str) -> None:
        self._page = page
        self._selector = selector

    def _elements(self) -> list[_FakeWhatsAppElement]:
        s = self._selector
        if s == "body":
            return [_FakeWhatsAppElement(self._page, "body", title="WhatsApp Web")]
        if self._page.qr_required and "Scan" in s:
            return [_FakeWhatsAppElement(self._page, "qr")]
        if not self._page.qr_required and 'data-tab="3"' in s:
            return [_FakeWhatsAppElement(self._page, "search")]
        if "span[title]" in s:
            q = self._page.search_query.strip().lower()
            return [
                _FakeWhatsAppElement(self._page, "chat", title=c)
                for c in self._page.contacts
                if not q or q in c.lower()
            ]
        if self._page.selected_chat and 'data-tab="10"' in s:
            return [_FakeWhatsAppElement(self._page, "composer")]
        if 'aria-label="Send"' in s and self._page.has_send_button:
            return [_FakeWhatsAppElement(self._page, "send")]
        return []

    def count(self) -> int:
        return len(self._elements())

    @property
    def first(self) -> _FakeWhatsAppElement:
        return self._elements()[0]

    def nth(self, idx: int) -> _FakeWhatsAppElement:
        return self._elements()[idx]


class _FakeWhatsAppPage:
    def __init__(
        self,
        *,
        contacts: list[str] | None = None,
        qr_required: bool = False,
        has_send_button: bool = True,
    ) -> None:
        self.url = "about:blank"
        self.contacts = contacts if contacts is not None else ["Mom", "Work Group"]
        self.qr_required = qr_required
        self.has_send_button = has_send_button
        self.search_query = ""
        self.selected_chat: str | None = None
        self.typed_chunks: list[str] = []
        self.clicks: list[tuple[str, str]] = []
        self.pressed: list[str] = []
        self.sent = False
        self.keyboard = SimpleNamespace(
            press=self._press,
            insert_text=lambda t: self.typed_chunks.append(t),
        )

    def _press(self, key: str) -> None:
        self.pressed.append(key)
        if key == "Enter":
            self.sent = True

    def set_default_timeout(self, ms: int) -> None:
        pass

    def is_closed(self) -> bool:
        return False

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.url = url

    def wait_for_timeout(self, ms: int) -> None:
        pass

    def locator(self, selector: str) -> _FakeWhatsAppLocator:
        return _FakeWhatsAppLocator(self, selector)


def _make_controller(tmp_path: Path, page: _FakeWhatsAppPage) -> BrowserController:
    class _FakeCtx:
        def __init__(self) -> None:
            self.pages = [page]

        def new_page(self) -> _FakeWhatsAppPage:
            return page

        def close(self) -> None:
            pass

    class _FakePW:
        def __init__(self) -> None:
            self.chromium = SimpleNamespace(launch_persistent_context=lambda **kw: _FakeCtx())

        def stop(self) -> None:
            pass

    return BrowserController(
        profile_dir=tmp_path / "profile",
        playwright_factory=lambda: _FakePW(),
    )


def test_whatsapp_tool_registered_with_confirmation() -> None:
    registry = build_default_registry()
    spec = registry.get_spec("send_whatsapp_message")
    assert spec is not None
    assert spec.requires_confirmation is True
    assert registry.requires_confirmation("send_whatsapp_message") is True


def test_whatsapp_send_message_happy_path(tmp_path: Path) -> None:
    page = _FakeWhatsAppPage(contacts=["Mom", "Office"])
    controller = _make_controller(tmp_path, page)
    try:
        out = send_whatsapp_message("Mom", "Reaching in 10 mins", send=True, controller=controller)
        assert out == "Sent WhatsApp message to 'Mom': Reaching in 10 mins"
        assert page.selected_chat == "Mom"
        assert page.typed_chunks == ["Reaching in 10 mins"]
        assert page.sent is True
    finally:
        controller.close()


def test_whatsapp_draft_only_does_not_send(tmp_path: Path) -> None:
    page = _FakeWhatsAppPage(contacts=["Mom"])
    controller = _make_controller(tmp_path, page)
    try:
        out = send_whatsapp_message("Mom", "Call me when free", send=False, controller=controller)
        assert out == "Drafted WhatsApp message to 'Mom' (not sent yet): Call me when free"
        assert page.typed_chunks == ["Call me when free"]
        assert page.sent is False
    finally:
        controller.close()


def test_whatsapp_qr_login_required_message(tmp_path: Path) -> None:
    page = _FakeWhatsAppPage(qr_required=True)
    controller = _make_controller(tmp_path, page)
    try:
        out = send_whatsapp_message("Mom", "Hello", send=True, controller=controller)
        assert "QR code" in out
        assert page.sent is False
    finally:
        controller.close()


def test_whatsapp_missing_contact_returns_error(tmp_path: Path) -> None:
    page = _FakeWhatsAppPage(contacts=["Mom", "Work"])
    controller = _make_controller(tmp_path, page)
    try:
        out = send_whatsapp_message("UnknownPerson", "Hi", send=True, controller=controller)
        assert out == "Error: Could not find a WhatsApp chat matching 'UnknownPerson'."
        assert page.sent is False
    finally:
        controller.close()


def test_whatsapp_rejects_empty_contact_or_message(tmp_path: Path) -> None:
    page = _FakeWhatsAppPage()
    controller = _make_controller(tmp_path, page)
    try:
        err_contact = send_whatsapp_message("   ", "Hi", controller=controller)
        err_msg = send_whatsapp_message("Mom", "   ", controller=controller)
        assert err_contact == "Error: Recipient contact cannot be empty."
        assert err_msg == "Error: Message text cannot be empty."
        assert controller.is_running is False
    finally:
        controller.close()
