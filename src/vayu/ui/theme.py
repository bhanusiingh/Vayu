"""Dark Spotlight-style color palette, typography, and QSS tokens for Vayu Phase 7 UI."""

from __future__ import annotations

# Core Surface & Border Colors
BG_PRIMARY = "#0B0F19"
BG_PRIMARY_RGBA = "rgba(11, 15, 25, 240)"  # ~94% opacity obsidian slate
BG_ELEVATED = "#111827"
BG_CODE = "#0D1321"
BG_HOVER = "#1E293B"
BORDER_SUBTLE = "#1E293B"
BORDER_FOCUS = "#38BDF8"

# Typography Colors
TEXT_PRIMARY = "#F8FAFC"
TEXT_SECONDARY = "#94A3B8"
TEXT_MUTED = "#64748B"

# Semantic Status & Brand Accents
ACCENT_CYAN = "#38BDF8"
STATUS_EMERALD = "#10B981"
STATUS_AMBER = "#F59E0B"
STATUS_ROSE = "#F43F5E"

# Syntax Highlighting Tokens
SYNTAX_KEYWORD = "#38BDF8"
SYNTAX_STRING = "#34D399"
SYNTAX_NUMBER = "#FBBF24"
SYNTAX_COMMENT = "#64748B"
SYNTAX_PREPROC = "#A78BFA"

# Typography Families & Metrics
FONT_UI = "Segoe UI"
FONT_MONO = "Cascadia Code"
FONT_MONO_FALLBACK = "Consolas"
HUD_CORNER_RADIUS = 14
HUD_WIDTH = 680
HUD_MAX_HEIGHT = 540
HUD_FULLSCREEN_MAX_CONTENT_WIDTH = 960


def build_hud_stylesheet() -> str:
    """Return cohesive QSS styling for the floating Vayu HUD and child widgets."""
    return f"""
    QWidget#VayuHudRoot {{
        background: transparent;
        font-family: "{FONT_UI}";
        font-size: 13px;
        color: {TEXT_PRIMARY};
    }}
    QWidget#VayuHudRoot[opaque_fallback="true"] {{
        background-color: {BG_PRIMARY};
    }}

    QFrame#VayuHudContainer {{
        background-color: {BG_PRIMARY_RGBA};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: {HUD_CORNER_RADIUS}px;
    }}
    QWidget#VayuHudRoot[opaque_fallback="true"] QFrame#VayuHudContainer,
    QFrame#VayuHudContainer[opaque_fallback="true"] {{
        background-color: {BG_PRIMARY};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 0px;
    }}
    QFrame#VayuHudContainer[fullscreen="true"] {{
        background-color: {BG_PRIMARY};
        border: none;
        border-radius: 0px;
    }}
    QLabel#VayuClickBanner {{
        background-color: rgba(245, 158, 11, 28);
        border: 1px solid {STATUS_AMBER};
        border-radius: 8px;
        color: {STATUS_AMBER};
        font-size: 12px;
        font-weight: 600;
        padding: 5px 10px;
    }}

    QLineEdit#VayuCommandInput {{
        background: transparent;
        border: none;
        color: {TEXT_PRIMARY};
        font-family: "{FONT_UI}";
        font-size: 13.5px;
        padding: 6px 4px;
        selection-background-color: {ACCENT_CYAN};
        selection-color: {BG_PRIMARY};
    }}
    QLineEdit#VayuCommandInput[ghost_typing="true"] {{
        border: 1px solid {ACCENT_CYAN};
        border-radius: 7px;
        background-color: rgba(56, 189, 248, 20);
        padding: 5px 6px;
    }}

    QPushButton#VayuIconButton {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: 8px;
        padding: 5px;
    }}
    QPushButton#VayuIconButton:hover {{
        background-color: {BG_HOVER};
        border: 1px solid {BORDER_SUBTLE};
    }}
    QPushButton#VayuIconButton[active="true"] {{
        background-color: rgba(56, 189, 248, 36);
        border: 1px solid {ACCENT_CYAN};
    }}
    QPushButton#VayuIconButton[cursor_mode="virtual"] {{
        background-color: rgba(56, 189, 248, 36);
        border: 1px solid {ACCENT_CYAN};
    }}
    QPushButton#VayuIconButton[cursor_mode="real"] {{
        background-color: rgba(245, 158, 11, 38);
        border: 1px solid {STATUS_AMBER};
    }}
    QPushButton#VayuIconButton[speaking="true"] {{
        background-color: rgba(244, 63, 94, 42);
        border: 1px solid {STATUS_ROSE};
    }}

    QScrollArea#VayuBodyScroll {{
        background: transparent;
        border: none;
    }}
    QWidget#VayuBodyContent {{
        background: transparent;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 6px;
        margin: 2px 0px 2px 0px;
    }}
    QScrollBar::handle:vertical {{
        background: {BORDER_SUBTLE};
        min-height: 24px;
        border-radius: 3px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {TEXT_MUTED};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}

    QFrame#VayuUserBubble {{
        background-color: {BG_HOVER};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 10px;
    }}
    QLabel#VayuUserText {{
        color: {TEXT_PRIMARY};
        font-size: 13px;
    }}

    QLabel#VayuProseLabel {{
        color: {TEXT_PRIMARY};
        font-size: 13px;
        line-height: 1.45;
    }}
    QLabel#VayuThinkingLabel {{
        color: {TEXT_MUTED};
        font-size: 12px;
        font-style: italic;
    }}

    QFrame#VayuCodeCard {{
        background-color: {BG_CODE};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 10px;
    }}
    QFrame#VayuCodeHeader {{
        background-color: {BG_ELEVATED};
        border-top-left-radius: 9px;
        border-top-right-radius: 9px;
        border-bottom: 1px solid {BORDER_SUBTLE};
    }}
    QLabel#VayuCodeLang {{
        color: {TEXT_SECONDARY};
        font-family: "{FONT_UI}";
        font-size: 11px;
        font-weight: 600;
    }}
    QPushButton#VayuCopyButton {{
        background-color: transparent;
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 6px;
        color: {TEXT_SECONDARY};
        font-size: 11px;
        padding: 2px 8px;
    }}
    QPushButton#VayuCopyButton:hover {{
        background-color: {BG_HOVER};
        color: {TEXT_PRIMARY};
    }}
    QTextEdit#VayuCodeView {{
        background-color: {BG_CODE};
        color: {TEXT_PRIMARY};
        border: none;
        border-bottom-left-radius: 9px;
        border-bottom-right-radius: 9px;
        font-family: "{FONT_MONO}", "{FONT_MONO_FALLBACK}", monospace;
        font-size: 12.5px;
        padding: 8px 10px;
        selection-background-color: {ACCENT_CYAN};
        selection-color: {BG_PRIMARY};
    }}

    QFrame#VayuConfirmCard {{
        background-color: rgba(245, 158, 11, 22);
        border: 1px solid {STATUS_AMBER};
        border-radius: 10px;
    }}
    QFrame#VayuConfirmCard[destructive="true"] {{
        background-color: rgba(244, 63, 94, 24);
        border: 1px solid {STATUS_ROSE};
    }}
    QPushButton#VayuConfirmBtn {{
        background-color: {STATUS_EMERALD};
        color: {BG_PRIMARY};
        border: none;
        border-radius: 7px;
        font-size: 12px;
        font-weight: 600;
        padding: 5px 12px;
    }}
    QPushButton#VayuConfirmBtn[destructive="true"] {{
        background-color: {STATUS_ROSE};
        color: {TEXT_PRIMARY};
    }}
    QPushButton#VayuCancelBtn {{
        background-color: {BG_ELEVATED};
        color: {TEXT_SECONDARY};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 7px;
        font-size: 12px;
        padding: 5px 12px;
    }}
    QPushButton#VayuCancelBtn:hover {{
        background-color: {BG_HOVER};
        color: {TEXT_PRIMARY};
    }}

    QFrame#VayuDivider {{
        background-color: {BORDER_SUBTLE};
        max-height: 1px;
        min-height: 1px;
    }}

    QLabel#VayuTelemetryPill {{
        background-color: {BG_ELEVATED};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 6px;
        color: {TEXT_SECONDARY};
        font-size: 11px;
        padding: 2px 7px;
    }}
    QWidget#VayuHintStrip {{
        background-color: transparent;
    }}
    QLabel#VayuInlineHint {{
        color: {TEXT_SECONDARY};
        font-size: 11px;
        padding: 0px 2px;
    }}
    QFrame#VayuShortcutsCard {{
        background-color: {BG_ELEVATED};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 10px;
    }}
    QLabel#VayuShortcutsTitle {{
        color: {TEXT_PRIMARY};
        font-size: 11.5px;
        font-weight: 600;
    }}
    QLabel#VayuKeycapPill {{
        background-color: {BG_HOVER};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 5px;
        font-family: "{FONT_MONO}", "{FONT_MONO_FALLBACK}", monospace;
        font-size: 11px;
        padding: 2px 6px;
    }}
    QLabel#VayuShortcutDesc {{
        color: {TEXT_SECONDARY};
        font-size: 11.5px;
    }}
    QPushButton#VayuClearBtn {{
        background: transparent;
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 6px;
        color: {TEXT_SECONDARY};
        font-size: 11px;
        padding: 2px 8px;
    }}
    QPushButton#VayuClearBtn:hover {{
        background-color: {BG_HOVER};
        color: {TEXT_PRIMARY};
    }}
    """
