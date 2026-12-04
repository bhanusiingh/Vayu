"""Deterministic VisionIntent router detecting screen, active window, and webcam requests."""

from __future__ import annotations

import re

from vayu.vision.capture import VisionSource

_NEGATIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(?:open|launch|start|close)\s+.*(?:settings|folder|directory|app)\b", re.IGNORECASE),
    re.compile(r"\b(?:screenshot\s+folder|screenshots\s+folder|camera\s+app|record\s+screen)\b", re.IGNORECASE),
    re.compile(r"\b(?:take|save|capture)\s+(?:a\s+)?screenshot\b", re.IGNORECASE),
    re.compile(r"\b(?:how\s+does|what\s+is)\s+screen\s+resolution\b", re.IGNORECASE),
    re.compile(r"\b(?:screen\s+brightness|screen\s+recorder|screen\s+saver)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:chat\s*box|chatbox|chat\s*bar|chatbar|input\s*box|input\s*field|text\s*box|textbox|text\s*field|prompt\s*box|compose\s*box|search\s*bar)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:rewrite|type|write|replace|rephrase|paste|draft|improve|edit|likho|badlo)\b.*\b(?:in|into)\s+(?:this\s+|the\s+|my\s+|active\s+)?(?:editor|box|bar|field)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:selected\s+text|highlighted\s+text|(?:what\s+i|i\s+have)\s+(?:selected|highlighted)|where\s+i\s+click)\b",
        re.IGNORECASE,
    ),
)

_WEBCAM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:look|see|check|watch|view|show|dekho|dekh|batao)\b.*\b(?:camera|webcam|cam)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:camera|webcam|cam)\b.*\b(?:look|see|dekho|dekh|holding|front|pe|se|me|mein|show|what|who)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:what\s+am\s+i\s+holding|who\s+is\s+in\s+front|mujhe\s+dekho|meri\s+shakl)\b",
        re.IGNORECASE,
    ),
)

_WINDOW_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:look\s+at|check|read|see|fix|debug|explain|inspect|dekho)\b.*\b(?:this|current|active|focused)\s+(?:window|app|tab|editor|code|ide|terminal)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:this|current|active|focused)\s+(?:window|app|tab|editor|ide|terminal)\b.*\b(?:what|error|bug|issue|kya|dekho|read|fix|check)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:is\s+window\s+(?:me|mein)\s+kya\s+hai|read\s+this\s+code|fix\s+this\s+error\s+in\s+my\s+editor)\b",
        re.IGNORECASE,
    ),
)

_SCREEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:look\s+at|check|read|see|fix|debug|explain|describe|analyze|solve|dekho|padho|batao)\b.*\b(?:my\s+)?(?:screen|creen|scren|screeen)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:what(?:'s|\s+is)?|whats|which|kya)\b.*\b(?:on|in)\s+(?:the\s+|my\s+)?(?:screen|creen|scren|screeen)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:my\s+)?(?:screen|creen|scren|screeen)\b.*\b(?:what|whats|what's|error|bug|kya|hai|dekho|pe|par|showing|visible)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:meri\s+(?:screen|creen)\s+dekho|(?:screen|creen)\s+(?:pe|par)\s+kya\s+hai)\b",
        re.IGNORECASE,
    ),
)

_CLICK_GRID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:click|clck|tap|press|select|slect|choose|pick)\b.*\b(?:answer|answr|corre\s+answer|option|choice|button|icon|link|tab|mcq|quiz|right\s+one)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:select|slect|choose|pick)\s+(?:the\s+)?(?:correct|right|best|corre)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:click|clck|tap|press|slect|corre\s+answer|cross\s+icon|close\s+button|"
        r"close\s+icon|not\s+clicked|click\s+again|submit\s+button|check\s*box|radio\s+button)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:solve|answer)\b.*\b(?:quiz|mcq)\b|\b(?:solve)\b.*\b(?:screen|creen|scren|question)\b",
        re.IGNORECASE,
    ),
)

_SCREEN_ACTION_CLICK_VERB_RE = re.compile(
    r"\b(?:click|clck|tap|press|select|slect|choose|pick|type|search|solve|"
    r"click\s+again|not\s+clicked|cross\s+icon|close\s+button|close\s+icon|"
    r"submit\s+button|check\s*box|radio\s+button)\b",
    re.IGNORECASE,
)

_READONLY_VISION_ASK_RE = re.compile(
    r"\b(?:tell\s+me|what(?:'s|\s+is)|which\s+(?:one|option|is)|explain|read|describe)\b",
    re.IGNORECASE,
)
_NEGATED_ACTION_CLAUSE_RE = re.compile(
    r"\b(?:do\s+not|don't|never|without)\s+(?:click|open|select|type|press|touch)\b[^.,;!?]*",
    re.IGNORECASE,
)


class VisionRouter:
    """Lightweight deterministic detector for screen, active-window, webcam, and click-grid intents."""

    def needs_click_grid(self, user_text: str) -> bool:
        """Return True when the prompt aims to click/tap/select an on-screen visual target."""
        cleaned = " ".join(user_text.strip().split())
        if not cleaned:
            return False
        cleaned = _NEGATED_ACTION_CLAUSE_RE.sub(" ", cleaned)
        cleaned = " ".join(cleaned.split())
        if not cleaned:
            return False
        for neg in _NEGATIVE_PATTERNS:
            if neg.search(cleaned):
                return False
        if _READONLY_VISION_ASK_RE.search(cleaned) and not _SCREEN_ACTION_CLICK_VERB_RE.search(cleaned):
            return False
        return any(pat.search(cleaned) for pat in _CLICK_GRID_PATTERNS)

    def detect(self, user_text: str) -> VisionSource | None:
        """Return `'screen'`, `'window'`, `'webcam'`, or `None` if no visual capture is needed."""
        cleaned = " ".join(user_text.strip().split())
        if not cleaned:
            return None

        for neg in _NEGATIVE_PATTERNS:
            if neg.search(cleaned):
                return None

        for pat in _WEBCAM_PATTERNS:
            if pat.search(cleaned):
                return "webcam"

        for pat in _WINDOW_PATTERNS:
            if pat.search(cleaned):
                return "window"

        for pat in _SCREEN_PATTERNS:
            if pat.search(cleaned):
                return "screen"

        for pat in _CLICK_GRID_PATTERNS:
            if pat.search(cleaned):
                return "screen"

        return None
