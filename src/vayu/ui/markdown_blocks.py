"""Markdown prose vs fenced code block parser, syntax highlighter, and copyable code cards."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from vayu.ui import theme
from vayu.ui.icons import render_vector_icon

_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})([^\n]*)$")

_LANG_LABELS: dict[str, str] = {
    "cpp": "C++",
    "c++": "C++",
    "cc": "C++",
    "cxx": "C++",
    "c": "C",
    "py": "Python",
    "python": "Python",
    "js": "JavaScript",
    "javascript": "JavaScript",
    "ts": "TypeScript",
    "typescript": "TypeScript",
    "ps1": "PowerShell",
    "powershell": "PowerShell",
    "pwsh": "PowerShell",
    "sh": "Shell",
    "bash": "Bash",
    "json": "JSON",
    "sql": "SQL",
    "html": "HTML",
    "css": "CSS",
    "md": "Markdown",
    "text": "Text",
    "": "Code",
}


@dataclass(frozen=True)
class ContentSegment:
    """A parsed prose or fenced code block segment from an assistant response."""

    kind: str  # "prose" or "code"
    text: str
    language: str = ""
    closed: bool = True


def normalize_language_label(raw_lang: str) -> str:
    """Return a clean human-readable language badge for fenced code blocks."""
    cleaned = raw_lang.strip().lower()
    if cleaned in _LANG_LABELS:
        return _LANG_LABELS[cleaned]
    return raw_lang.strip().upper() if len(raw_lang.strip()) <= 4 else raw_lang.strip().title()


def parse_response_blocks(markdown_text: str) -> list[ContentSegment]:
    """Split assistant Markdown into ordered prose and fenced code block segments.

    Handles both closed fences (```` ```cpp ... ``` ````) and in-progress unclosed fences
    so streaming code appears inside a code card immediately before closing backticks arrive.
    """
    if not markdown_text:
        return []

    lines = markdown_text.splitlines(keepends=True)
    segments: list[ContentSegment] = []
    prose_buf: list[str] = []
    code_buf: list[str] = []
    in_code = False
    fence_char = "`"
    fence_len = 3
    code_lang = ""

    def _flush_prose() -> None:
        if not prose_buf:
            return
        text = "".join(prose_buf).strip("\r\n")
        prose_buf.clear()
        if text.strip():
            segments.append(ContentSegment(kind="prose", text=text))

    for line in lines:
        stripped = line.rstrip("\r\n")
        if not in_code:
            m = _FENCE_OPEN_RE.match(stripped)
            if m:
                _flush_prose()
                fence_tok = m.group(1)
                fence_char = fence_tok[0]
                fence_len = len(fence_tok)
                code_lang = normalize_language_label(m.group(2))
                code_buf.clear()
                in_code = True
                continue
            prose_buf.append(line)
        else:
            close_candidate = stripped.strip()
            if (
                close_candidate
                and set(close_candidate) == {fence_char}
                and len(close_candidate) >= fence_len
            ):
                code_text = "".join(code_buf).rstrip("\r\n")
                segments.append(
                    ContentSegment(kind="code", text=code_text, language=code_lang, closed=True)
                )
                code_buf.clear()
                in_code = False
                continue
            code_buf.append(line)

    if in_code:
        code_text = "".join(code_buf).rstrip("\r\n")
        segments.append(
            ContentSegment(kind="code", text=code_text, language=code_lang, closed=False)
        )
    else:
        _flush_prose()

    return segments


def markdown_prose_to_html(text: str) -> str:
    """Convert lightweight Markdown prose into clean dark-themed HTML for `QLabel`."""
    lines = text.splitlines()
    html_lines: list[str] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            html_lines.append("<br/>")
            continue

        heading_match = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if heading_match:
            inner = _format_inline_html(heading_match.group(2))
            html_lines.append(
                f'<div style="font-weight:600; color:{theme.TEXT_PRIMARY}; margin:4px 0;">{inner}</div>'
            )
            continue

        bullet_match = re.match(r"^[-*+]\s+(.+)$", stripped)
        if bullet_match:
            inner = _format_inline_html(bullet_match.group(1))
            html_lines.append(f"&nbsp;&nbsp;&bull;&nbsp;{inner}<br/>")
            continue

        html_lines.append(_format_inline_html(stripped) + "<br/>")

    rendered = "".join(html_lines).removesuffix("<br/>")
    return rendered


_LONG_TOKEN_RE = re.compile(r"\S{28,}")
_BREAK_DELIM_RE = re.compile(r"([/\\_.\?&=\-:,]+)")


def soft_break_long_tokens(text: str, *, chunk: int = 24) -> str:
    """Insert invisible zero-width break points inside very long unspaced runs so Qt wraps cleanly."""
    if not text or len(text) < 28:
        return text

    def _split_token(match: re.Match[str]) -> str:
        tok = match.group(0)
        parts = _BREAK_DELIM_RE.split(tok)
        out: list[str] = []
        for part in parts:
            if not part:
                continue
            if len(part) > chunk:
                for i in range(0, len(part), chunk):
                    seg = part[i : i + chunk]
                    out.append(seg)
                    if i + chunk < len(part):
                        out.append("\u200b")
            else:
                out.append(part)
                if _BREAK_DELIM_RE.fullmatch(part):
                    out.append("\u200b")
        return "".join(out).rstrip("\u200b")

    return _LONG_TOKEN_RE.sub(_split_token, text)


def _format_inline_html(raw: str) -> str:
    escaped = html.escape(soft_break_long_tokens(raw))
    escaped = re.sub(
        r"`([^`]+)`",
        rf'<code style="background-color:{theme.BG_ELEVATED}; color:{theme.ACCENT_CYAN}; '
        rf'padding:1px 4px; border-radius:4px; font-family:{theme.FONT_MONO},{theme.FONT_MONO_FALLBACK};">\1</code>',
        escaped,
    )
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"\*([^*]+)\*", r"<i>\1</i>", escaped)
    return escaped


class CodeSyntaxHighlighter(QSyntaxHighlighter):
    """Fast regex syntax highlighter for C++, Python, JS/TS, Shell, and JSON code cards."""

    _KEYWORDS = (
        "auto|bool|break|case|catch|char|class|const|constexpr|continue|def|default|delete|do|"
        "double|elif|else|enum|except|false|False|finally|float|for|from|if|import|in|inline|int|"
        "is|lambda|let|long|namespace|new|nil|None|not|nullptr|or|private|public|raise|return|"
        "short|signed|sizeof|static|struct|switch|template|this|throw|true|True|try|typedef|"
        "typename|unsigned|using|var|virtual|void|while|with|yield"
    )

    def __init__(self, document) -> None:
        super().__init__(document)
        self._rules: list[tuple[re.Pattern[str], QTextCharFormat]] = []

        kw_fmt = QTextCharFormat()
        kw_fmt.setForeground(QColor(theme.SYNTAX_KEYWORD))
        kw_fmt.setFontWeight(QFont.Weight.DemiBold)
        self._rules.append((re.compile(rf"\b(?:{self._KEYWORDS})\b"), kw_fmt))

        num_fmt = QTextCharFormat()
        num_fmt.setForeground(QColor(theme.SYNTAX_NUMBER))
        self._rules.append((re.compile(r"\b\d+(?:\.\d+)?\b"), num_fmt))

        pre_fmt = QTextCharFormat()
        pre_fmt.setForeground(QColor(theme.SYNTAX_PREPROC))
        self._rules.append((re.compile(r"^\s*#\s*(?:include|define|ifdef|ifndef|endif|pragma)\b.*$"), pre_fmt))

        str_fmt = QTextCharFormat()
        str_fmt.setForeground(QColor(theme.SYNTAX_STRING))
        self._rules.append((re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|\'[^\'\\]*(?:\\.[^\'\\]*)*\''), str_fmt))

        cmt_fmt = QTextCharFormat()
        cmt_fmt.setForeground(QColor(theme.SYNTAX_COMMENT))
        cmt_fmt.setFontItalic(True)
        self._rules.append((re.compile(r"//[^\n]*"), cmt_fmt))
        self._rules.append((re.compile(r"#(?![ \t]*(?:include|define|ifdef|ifndef|endif|pragma)\b)[^\n]*"), cmt_fmt))

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        for pattern, fmt in self._rules:
            for match in pattern.finditer(text):
                self.setFormat(match.start(), match.end() - match.start(), fmt)


class CodeBlockCard(QFrame):
    """Dark syntax-highlighted code container with language badge and 1-click Copy button."""

    def __init__(
        self,
        code: str,
        language: str = "Code",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("VayuCodeCard")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._raw_code = code

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame(self)
        header.setObjectName("VayuCodeHeader")
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(10, 5, 8, 5)
        h_layout.setSpacing(8)

        self._lang_label = QLabel(language or "Code", header)
        self._lang_label.setObjectName("VayuCodeLang")
        h_layout.addWidget(self._lang_label)
        h_layout.addStretch(1)

        self._copy_btn = QPushButton(" Copy", header)
        self._copy_btn.setObjectName("VayuCopyButton")
        self._copy_btn.setIcon(render_vector_icon("copy", theme.TEXT_SECONDARY, size=13))
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.clicked.connect(self._copy_code)
        h_layout.addWidget(self._copy_btn)
        root.addWidget(header)

        self._editor = QTextEdit(self)
        self._editor.setObjectName("VayuCodeView")
        self._editor.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._editor.setReadOnly(True)
        self._editor.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self._editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._highlighter = CodeSyntaxHighlighter(self._editor.document())
        self._editor.setPlainText(code)
        root.addWidget(self._editor)

        self._resize_editor_height()

    @property
    def raw_code(self) -> str:
        return self._raw_code

    def set_code(self, code: str, language: str = "Code") -> None:
        """Update displayed code cleanly without recreating the widget while streaming."""
        self._raw_code = code
        self._lang_label.setText(language or "Code")
        self._editor.setPlainText(code)
        self._resize_editor_height()

    def _resize_editor_height(self) -> None:
        line_count = max(1, self._raw_code.count("\n") + 1)
        height = min(240, max(44, line_count * 19 + 20))
        self._editor.setFixedHeight(height)

    def _copy_code(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._raw_code)
        self._copy_btn.setText(" Copied")
        self._copy_btn.setIcon(render_vector_icon("check", theme.STATUS_EMERALD, size=13))
        QTimer.singleShot(1500, self._reset_copy_button)

    def _reset_copy_button(self) -> None:
        try:
            self._copy_btn.setText(" Copy")
            self._copy_btn.setIcon(render_vector_icon("copy", theme.TEXT_SECONDARY, size=13))
        except RuntimeError:
            pass
