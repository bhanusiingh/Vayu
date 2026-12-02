"""Sub-50 ms deterministic Fast-Path Router for single-intent Windows commands."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from vayu.tools.app_indexer import get_default_app_index
from vayu.tools.browser import WEBSITE_SHORTHANDS
from vayu.tools.system import APP_ALIASES

KNOWN_FOLDERS: dict[str, str] = {
    "desktop": "desktop",
    "downloads": "downloads",
    "download": "downloads",
    "documents": "documents",
    "my documents": "documents",
    "pictures": "pictures",
    "videos": "videos",
    "music": "music",
    "projects": "projects",
    "home": "home",
}

_BROWSERS = r"(chrome|google\s+chrome|brave(?:\s+browser)?|edge|microsoft\s+edge|msedge)"
_OPEN_VERB = r"(?:open|launch|start|run|kholo|khol\s+do|open\s+karo)"

# Browser + profile + optional site (checked before generic "and" guard)
_BROWSER_GUEST_RE = re.compile(
    rf"^{_OPEN_VERB}\s+{_BROWSERS}\s+(?:in\s+)?guest(?:\s+mode|\s+profile)?$",
    re.IGNORECASE,
)
_BROWSER_SITE_PROFILE_RE = re.compile(
    rf"^{_OPEN_VERB}\s+(.+?)\s+in\s+{_BROWSERS}\s+(?:with|using)\s+(?:the\s+)?(?:profile\s+)?(.+?)(?:\s+profile)?$",
    re.IGNORECASE,
)
_CLOSE_TAB_IN_BROWSER_RE = re.compile(
    r"^close\s+(?:the\s+)?(?:active\s+|current\s+|this\s+)?tab\s+in\s+(.+)$",
    re.IGNORECASE,
)
_CLOSE_TARGET_TAB_RE = re.compile(
    r"^close\s+(?:the\s+)?(.+?)\s+tab(?:\s+in\s+(.+))?$",
    re.IGNORECASE,
)
_CLOSE_THIS_TAB_RE = re.compile(
    r"^close\s+(?:the\s+)?(?:active\s+|current\s+|this\s+)?tab$",
    re.IGNORECASE,
)
_BROWSER_PROFILE_RE_1 = re.compile(
    rf"^{_OPEN_VERB}\s+{_BROWSERS}\s+(?:with|using|and\s+(?:selec[t]?|choose|pick|use)|selec[t]?|choose|pick)\s+(?:the\s+)?(?:profile\s+)?(.+?)(?:\s+profile)?$",
    re.IGNORECASE,
)
_BROWSER_PROFILE_RE_2 = re.compile(
    rf"^{_OPEN_VERB}\s+{_BROWSERS}\s+(.+?)\s+profile$",
    re.IGNORECASE,
)
_BROWSER_PROFILE_RE_3 = re.compile(
    rf"^{_OPEN_VERB}\s+(.+?)\s+profile\s+(?:in|on|with)\s+{_BROWSERS}$",
    re.IGNORECASE,
)
_BROWSER_PROFILE_HINGLISH_RE = re.compile(
    rf"^{_BROWSERS}\s+(?:me|mein)\s+(.+?)\s+profile\s+(?:kholo|khol\s+do|open\s+karo)$",
    re.IGNORECASE,
)
_SITE_IN_BROWSER_RE = re.compile(
    rf"^{_OPEN_VERB}\s+(.+?)\s+in\s+{_BROWSERS}$",
    re.IGNORECASE,
)
_SITE_IN_BROWSER_HINGLISH_RE = re.compile(
    rf"^{_BROWSERS}\s+(?:me|mein)\s+(.+?)\s+(?:kholo|khol\s+do|open\s+karo)$",
    re.IGNORECASE,
)
_SAME_TAB_RE = re.compile(
    r"^(?:open|go\s+to|visit|navigate(?:\s+to)?|write|type|kholo|chalao)\s+(.+?)\s+"
    r"(?:in|on)\s+(?:this|the\s+same|same|current|active)\s+tab$",
    re.IGNORECASE,
)

# Media / YouTube / Browser controls
_PLAY_YOUTUBE_RE = re.compile(
    r"^play\s+(.+?)\s+on\s+(?:youtube|yt)$",
    re.IGNORECASE,
)
_PLAY_YOUTUBE_HINGLISH_RE = re.compile(
    r"^(?:youtube|yt)\s+(?:par|pe)\s+(.+?)\s+(?:chalao|chala\s+do|play\s+karo)$",
    re.IGNORECASE,
)
_BROWSER_CONTROL_MAP: dict[str, str] = {
    "pause video": "pause",
    "pause the video": "pause",
    "resume video": "play",
    "resume the video": "play",
    "play video": "play",
    "play the video": "play",
    "mute video": "mute",
    "mute the video": "mute",
    "unmute video": "unmute",
    "unmute the video": "unmute",
    "fullscreen": "fullscreen",
    "full screen": "fullscreen",
    "fullscreen video": "fullscreen",
    "scroll down": "scroll_down",
    "scroll up": "scroll_up",
    "close browser": "close",
    "close the browser": "close",
}

_BLOCKED_CONNECTORS_RE = re.compile(
    r"(?:,|;|&&|\n|\b(?:and|then|also|plus|aur|fir|phir|after\s+that|baad\s+me|uske\s+baad)\b)",
    re.IGNORECASE,
)
_BLOCKED_VERBS_RE = re.compile(
    r"\b(?:create|write|make|append|read|delete|remove|explain|summarize|banao|likho|padho|hatao|samjhao)\b",
    re.IGNORECASE,
)
_CODE_VERB_RE = re.compile(r"\bcode\b", re.IGNORECASE)
_VSCODE_PHRASE_RE = re.compile(r"\b(?:vs\s*code|visual\s+studio\s+code)\b", re.IGNORECASE)
_OPEN_CODE_ONLY_RE = re.compile(
    r"^(?:open|launch|start|run)?\s*(?:vs\s*)?code\s*(?:app|kholo|khol|open\s+karo|chalao)?$",
    re.IGNORECASE,
)

_POLITE_PREFIX_RE = re.compile(
    r"^(?:hey\s+vayu|vayu|bhai|yaar|please|plz|pls|just|can\s+you|could\s+you|would\s+you|zara|jaldi)\b[\s,:-]*",
    re.IGNORECASE,
)

_TIME_RE = re.compile(
    r"^(?:what(?:'s|\s+is)\s+the\s+time|what\s+time\s+is\s+it|current\s+time|time|"
    r"time\s+kya\s+hua(?:\s+hai)?|time\s+batao|kitna\s+baja(?:\s+hai)?|kitne\s+baje(?:\s+hain)?)$",
    re.IGNORECASE,
)

_SYSINFO_RE = re.compile(
    r"^(?:battery(?:\s+status|\s+level|\s+percentage|\s+kitni\s+hai)?|check\s+battery|"
    r"system\s+stats|system\s+info|system\s+status|pc\s+stats|cpu\s+usage|ram\s+usage)$",
    re.IGNORECASE,
)

_HOTSPOT_PREFIX = r"(?:(?:my|the|windows|mere\s+laptop\s+ka|mera|laptop\s+ka)\s+)?(?:mobile\s+)?hotspot"
_HOTSPOT_ON_RE = re.compile(
    rf"^(?:(?:turn\s+on|switch\s+on|enable|start|open|on\s+karo|chalu\s+karo|kholo)\s+{_HOTSPOT_PREFIX}|"
    rf"turn\s+{_HOTSPOT_PREFIX}\s+on|"
    rf"{_HOTSPOT_PREFIX}\s+(?:on|on\s+karo|on\s+kar\s+do|chalu|chalu\s+karo|chalu\s+kar\s+do|kholo|khol\s+do|enable|start))$",
    re.IGNORECASE,
)
_HOTSPOT_OFF_RE = re.compile(
    rf"^(?:(?:turn\s+off|switch\s+off|disable|stop|close|band\s+karo)\s+{_HOTSPOT_PREFIX}|"
    rf"turn\s+{_HOTSPOT_PREFIX}\s+off|"
    rf"{_HOTSPOT_PREFIX}\s+(?:off|off\s+karo|off\s+kar\s+do|band|band\s+karo|band\s+kar\s+do|disable|stop|close))$",
    re.IGNORECASE,
)
_HOTSPOT_STATUS_RE = re.compile(
    rf"^(?:(?:check|show|get|what(?:'s|\s+is)\s+(?:my|the)?)\s+{_HOTSPOT_PREFIX}(?:\s+(?:status|password|ssid|credentials|details))?|"
    rf"{_HOTSPOT_PREFIX}\s+(?:status|password|ssid|credentials|details|ka\s+password(?:\s+kya\s+hai)?|password\s+batao|ssid\s+batao))$",
    re.IGNORECASE,
)

_WIFI_RE = re.compile(
    r"^(?:(turn\s+on|switch\s+on|enable|turn\s+off|switch\s+off|disable|toggle|check)\s+)?wi-?fi"
    r"(?:\s+(on|off|toggle|status|on\s+karo|off\s+karo|chalu\s+karo|band\s+karo))?$",
    re.IGNORECASE,
)
_BT_RE = re.compile(
    r"^(?:(turn\s+on|switch\s+on|enable|turn\s+off|switch\s+off|disable|toggle|check)\s+)?(?:bluetooth|bt)"
    r"(?:\s+(on|off|toggle|status|on\s+karo|off\s+karo|chalu\s+karo|band\s+karo))?$",
    re.IGNORECASE,
)
_NIGHT_LIGHT_RE = re.compile(
    r"^(?:(turn\s+on|switch\s+on|enable|turn\s+off|switch\s+off|disable|toggle|check)\s+)?(?:night|blue)\s*light"
    r"(?:\s+(on|off|toggle|status|on\s+karo|off\s+karo|chalu\s+karo|band\s+karo))?$",
    re.IGNORECASE,
)
_BRIGHTNESS_VAL_RE = re.compile(
    r"^(?:set\s+)?(?:screen\s+|display\s+)?brightness(?:\s+to)?\s+(\d{1,3})\s*%?$",
    re.IGNORECASE,
)
_BRIGHTNESS_STEP_RE = re.compile(
    r"^(?:(increase|raise|turn\s+up|decrease|lower|dim|turn\s+down|check)\s+)?(?:screen\s+|display\s+)?brightness"
    r"(?:\s+(up|down|status|badhao|kam\s+karo))?$",
    re.IGNORECASE,
)
_VOLUME_VAL_RE = re.compile(
    r"^(?:set\s+)?(?:master\s+)?(?:volume|audio|sound)(?:\s+to)?\s+(\d{1,3})\s*%?$",
    re.IGNORECASE,
)
_VOLUME_CTRL_RE = re.compile(
    r"^(?:(increase|raise|turn\s+up|decrease|lower|turn\s+down|mute|unmute|toggle|check)\s+)?(?:master\s+|system\s+)?(?:volume|audio|sound|speakers?)"
    r"(?:\s+(up|down|mute|unmute|toggle|status|badhao|kam\s+karo|band\s+karo|chalu\s+karo))?$",
    re.IGNORECASE,
)
_MIC_CTRL_RE = re.compile(
    r"^(?:(mute|unmute|toggle|check|turn\s+on|turn\s+off|enable|disable)\s+)?(?:my\s+)?(?:mic|microphone)"
    r"(?:\s+(mute|unmute|on|off|toggle|status|mute\s+karo|unmute\s+karo|band\s+karo|chalu\s+karo))?$",
    re.IGNORECASE,
)
_DARK_MODE_RE = re.compile(
    r"^(?:(turn\s+on|switch\s+on|enable|switch\s+to|turn\s+off|switch\s+off|disable|toggle|check)\s+)?(dark|light)\s+mode"
    r"(?:\s+(on|off|toggle|status|chalu\s+karo|band\s+karo))?$",
    re.IGNORECASE,
)
_KEEP_AWAKE_RE = re.compile(
    r"^(?:(turn\s+on|enable|turn\s+off|disable|stop|toggle|check)\s+)?(?:keep\s+(?:screen\s+|pc\s+)?awake|stay\s+awake|caffeine)"
    r"(?:\s+(on|off|toggle|status))?$",
    re.IGNORECASE,
)
_DESKTOP_ICONS_RE = re.compile(
    r"^(?:(hide|show|toggle|check)\s+)?desktop\s+icons"
    r"(?:\s+(hide|show|on|off|toggle|status|chhupao|dikhao|band\s+karo|chalu\s+karo))?$",
    re.IGNORECASE,
)
_PIN_WINDOW_RE = re.compile(
    r"^(?:(pin|unpin|toggle\s+pin)\s+(?:this\s+|the\s+|active\s+|current\s+)?window|always\s+on\s+top(?:\s+(on|off|toggle))?)$",
    re.IGNORECASE,
)
_POWER_LOCK_RE = re.compile(
    r"^lock\s+(?:my\s+|the\s+)?(?:pc|laptop|computer|screen|workstation)$",
    re.IGNORECASE,
)
_POWER_SCREEN_OFF_RE = re.compile(
    r"^(?:turn\s+off\s+(?:the\s+)?(?:screen|display|monitor)|(?:screen|display|monitor)\s+off)$",
    re.IGNORECASE,
)
_POWER_SLEEP_RE = re.compile(
    r"^(?:sleep\s+(?:my\s+|the\s+)?(?:pc|laptop|computer)|put\s+(?:my\s+|the\s+)?(?:pc|laptop|computer)\s+to\s+sleep)$",
    re.IGNORECASE,
)
_CURSOR_VIRTUAL_RE = re.compile(
    r"^(?:use\s+(?:your\s+own|the\s+virtual|vayu)\s+cursor|(?:switch\s+to\s+)?virtual\s+cursor(?:\s+mode)?|vayu\s+cursor)$",
    re.IGNORECASE,
)
_CURSOR_REAL_RE = re.compile(
    r"^(?:control\s+(?:my|the|real)\s+cursor|(?:switch\s+to\s+)?real\s+cursor(?:\s+mode)?|use\s+real\s+cursor)$",
    re.IGNORECASE,
)

_SEARCH_RE_1 = re.compile(
    r"^(?:search\s+(?:on\s+)?|find\s+(?:on\s+)?)(youtube|yt|google|github|stackoverflow)\s+(?:for\s+)?(.+)$",
    re.IGNORECASE,
)
_SEARCH_RE_2 = re.compile(
    r"^(youtube|yt|google|github|stackoverflow)\s+search\s+(?:for\s+)?(.+)$",
    re.IGNORECASE,
)
_SEARCH_RE_3 = re.compile(
    r"^search\s+(.+?)\s+on\s+(youtube|yt|google|github|stackoverflow)$",
    re.IGNORECASE,
)
_SEARCH_HINGLISH_RE = re.compile(
    r"^(youtube|yt|google|github|stackoverflow)\s+(?:par|pe)\s+(.+?)\s+search\s+(?:karo|kar\s+do|kar)$",
    re.IGNORECASE,
)

_OPEN_PREFIX_RE = re.compile(
    r"^(?:open\s+karo|khol\s+do|kholo|khol|chalao|chalu\s+karo|dikhao|open|launch|start|run|show|go\s+to|visit)\s+(.+)$",
    re.IGNORECASE,
)
_OPEN_SUFFIX_RE = re.compile(
    r"^(.+?)\s+(?:open\s+kar\s+do|open\s+karo|open\s+kar|khol\s+do|kholo|kholna|khol|chalao|chalu\s+karo|dikha\s+do|dikhao)$",
    re.IGNORECASE,
)

_WINDOWS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/][^<>:\"|?*]*$")
_URL_SCHEME_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
_DOMAIN_RE = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?$", re.IGNORECASE)
_FILE_EXT_TLD_DENYLIST = {
    "txt",
    "py",
    "cpp",
    "cc",
    "c",
    "h",
    "hpp",
    "js",
    "ts",
    "json",
    "md",
    "csv",
    "pdf",
    "png",
    "jpg",
    "jpeg",
    "webp",
    "exe",
    "bat",
    "ps1",
    "zip",
    "log",
    "yml",
    "yaml",
    "toml",
    "xml",
}


def _canonical_browser(raw_browser: str) -> str:
    lower = " ".join(raw_browser.lower().split())
    if "chrome" in lower:
        return "chrome"
    if "brave" in lower:
        return "brave"
    return "edge"


@dataclass(frozen=True)
class FastPathMatch:
    """Resolved deterministic tool invocation matched by `FastPathRouter`."""

    tool_name: str
    arguments: dict[str, Any]
    label: str


class FastPathRouter:
    """Sub-50 ms deterministic regex/keyword router for single-intent commands."""

    def match(self, user_text: str) -> FastPathMatch | None:
        """Return a `FastPathMatch` for simple single-intent commands, or `None` to use the LLM."""
        raw = " ".join(user_text.strip().split())
        if not raw:
            return None

        cleaned = raw.rstrip(".!?").strip()
        while True:
            updated = _POLITE_PREFIX_RE.sub("", cleaned).strip()
            if updated == cleaned:
                break
            cleaned = updated

        if not cleaned:
            return None

        # Check explicit browser + profile/site patterns BEFORE generic "and" guard
        # so "open chrome and select Bhanu profile" routes directly via Fast-Path.
        browser_match = self._match_browser_profile_or_site(cleaned)
        if browser_match is not None:
            return browser_match

        if self._has_multistep_or_generative_cue(raw):
            return None

        memory_match = self._match_memory(cleaned)
        if memory_match is not None:
            return memory_match

        close_tab_match = self._match_close_tab(cleaned)
        if close_tab_match is not None:
            return close_tab_match

        ctrl_action = _BROWSER_CONTROL_MAP.get(cleaned.lower())
        if ctrl_action is not None:
            return FastPathMatch(
                tool_name="browser_control",
                arguments={"action": ctrl_action},
                label=f"browser_control({ctrl_action})",
            )

        for yt_pat in (_PLAY_YOUTUBE_RE, _PLAY_YOUTUBE_HINGLISH_RE):
            m = yt_pat.match(cleaned)
            if m:
                query = m.group(1).strip().strip('"').strip("'")
                if query:
                    return FastPathMatch(
                        tool_name="play_youtube_video",
                        arguments={"query": query},
                        label="play_youtube_video",
                    )

        if _TIME_RE.match(cleaned):
            return FastPathMatch(
                tool_name="get_current_time",
                arguments={},
                label="get_current_time",
            )

        if _SYSINFO_RE.match(cleaned):
            return FastPathMatch(
                tool_name="get_system_info",
                arguments={},
                label="get_system_info",
            )

        hotspot_match = self._match_system_toggle(cleaned)
        if hotspot_match is not None:
            return hotspot_match

        cursor_match = self._match_cursor_mode(cleaned)
        if cursor_match is not None:
            return cursor_match

        search_match = self._match_search(cleaned)
        if search_match is not None:
            return search_match

        target = self._extract_open_target(cleaned)
        if target is None:
            return None

        return self._route_open_target(target)

    def _toggle_action_from_parts(self, pre: str | None, post: str | None, *, default: str = "toggle") -> str:
        raw = " ".join((pre or post or "").strip().lower().split())
        if not raw:
            return default
        if raw in {"on", "turn on", "switch on", "enable", "on karo", "chalu", "chalu karo", "chalu kar do"}:
            return "on"
        if raw in {"off", "turn off", "switch off", "disable", "stop", "off karo", "band", "band karo", "band kar do"}:
            return "off"
        if raw in {"status", "check"}:
            return "status"
        if raw in {"up", "increase", "raise", "turn up", "badhao"}:
            return "up"
        if raw in {"down", "decrease", "lower", "dim", "turn down", "kam karo"}:
            return "down"
        if raw in {"mute", "mute karo"}:
            return "mute"
        if raw in {"unmute", "unmute karo"}:
            return "unmute"
        if raw in {"hide", "chhupao"}:
            return "hide"
        if raw in {"show", "dikhao"}:
            return "show"
        return "toggle"

    def _match_cursor_mode(self, cleaned: str) -> FastPathMatch | None:
        if _CURSOR_VIRTUAL_RE.match(cleaned):
            return FastPathMatch(
                tool_name="set_cursor_mode",
                arguments={"mode": "virtual"},
                label="set_cursor_mode(virtual)",
            )
        if _CURSOR_REAL_RE.match(cleaned):
            return FastPathMatch(
                tool_name="set_cursor_mode",
                arguments={"mode": "real"},
                label="set_cursor_mode(real)",
            )
        return None

    def _match_system_toggle(self, cleaned: str) -> FastPathMatch | None:
        if _HOTSPOT_ON_RE.match(cleaned):
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "hotspot", "action": "on"},
                label="system_toggle(hotspot, on)",
            )
        if _HOTSPOT_OFF_RE.match(cleaned):
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "hotspot", "action": "off"},
                label="system_toggle(hotspot, off)",
            )
        if _HOTSPOT_STATUS_RE.match(cleaned):
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "hotspot", "action": "status"},
                label="system_toggle(hotspot, status)",
            )

        for pat, target_name in (
            (_WIFI_RE, "wifi"),
            (_BT_RE, "bluetooth"),
            (_NIGHT_LIGHT_RE, "night_light"),
        ):
            m = pat.match(cleaned)
            if m:
                act = self._toggle_action_from_parts(m.group(1), m.group(2))
                return FastPathMatch(
                    tool_name="system_toggle",
                    arguments={"target": target_name, "action": act},
                    label=f"system_toggle({target_name}, {act})",
                )

        m = _BRIGHTNESS_VAL_RE.match(cleaned)
        if m:
            val = max(0, min(100, int(m.group(1))))
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "brightness", "action": "set", "value": val},
                label=f"system_toggle(brightness, set={val})",
            )

        m = _BRIGHTNESS_STEP_RE.match(cleaned)
        if m and (m.group(1) or m.group(2)):
            act = self._toggle_action_from_parts(m.group(1), m.group(2), default="status")
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "brightness", "action": act},
                label=f"system_toggle(brightness, {act})",
            )

        m = _VOLUME_VAL_RE.match(cleaned)
        if m:
            val = max(0, min(100, int(m.group(1))))
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "volume", "action": "set", "value": val},
                label=f"system_toggle(volume, set={val})",
            )

        m = _VOLUME_CTRL_RE.match(cleaned)
        if m and (m.group(1) or m.group(2)):
            act = self._toggle_action_from_parts(m.group(1), m.group(2), default="status")
            if act == "off":
                act = "mute"
            elif act == "on":
                act = "unmute"
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "volume", "action": act},
                label=f"system_toggle(volume, {act})",
            )

        m = _MIC_CTRL_RE.match(cleaned)
        if m and (m.group(1) or m.group(2)):
            act = self._toggle_action_from_parts(m.group(1), m.group(2), default="toggle")
            if act == "off":
                act = "mute"
            elif act == "on":
                act = "unmute"
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "mic_mute", "action": act},
                label=f"system_toggle(mic_mute, {act})",
            )

        m = _DARK_MODE_RE.match(cleaned)
        if m:
            pre, kind, post = m.group(1), m.group(2).lower(), m.group(3)
            raw_act = self._toggle_action_from_parts(pre, post, default="on")
            if raw_act == "status":
                act = "status"
            elif raw_act == "toggle":
                act = "toggle"
            elif kind == "dark":
                act = "light" if raw_act == "off" else "dark"
            else:
                act = "dark" if raw_act == "off" else "light"
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "dark_mode", "action": act},
                label=f"system_toggle(dark_mode, {act})",
            )

        m = _KEEP_AWAKE_RE.match(cleaned)
        if m:
            act = self._toggle_action_from_parts(m.group(1), m.group(2), default="on")
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "keep_awake", "action": act},
                label=f"system_toggle(keep_awake, {act})",
            )

        m = _DESKTOP_ICONS_RE.match(cleaned)
        if m:
            act = self._toggle_action_from_parts(m.group(1), m.group(2), default="toggle")
            if act == "off":
                act = "hide"
            elif act == "on":
                act = "show"
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "desktop_icons", "action": act},
                label=f"system_toggle(desktop_icons, {act})",
            )

        m = _PIN_WINDOW_RE.match(cleaned)
        if m:
            lead = (m.group(1) or "").strip().lower()
            tail = (m.group(2) or "").strip().lower()
            if lead == "unpin" or tail == "off":
                act = "off"
            elif "toggle" in lead or tail == "toggle":
                act = "toggle"
            else:
                act = "on"
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "pin_window", "action": act},
                label=f"system_toggle(pin_window, {act})",
            )

        if _POWER_LOCK_RE.match(cleaned):
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "power", "action": "lock"},
                label="system_toggle(power, lock)",
            )
        if _POWER_SCREEN_OFF_RE.match(cleaned):
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "power", "action": "screen_off"},
                label="system_toggle(power, screen_off)",
            )
        if _POWER_SLEEP_RE.match(cleaned):
            return FastPathMatch(
                tool_name="system_toggle",
                arguments={"target": "power", "action": "sleep"},
                label="system_toggle(power, sleep)",
            )

        return None

    def _match_memory(self, cleaned: str) -> FastPathMatch | None:
        if re.match(
            r"^(?:what\s+do\s+you\s+remember(?:\s+about\s+me)?|show\s+(?:my\s+)?memor(?:y|ies)|"
            r"list\s+(?:my\s+)?(?:memories|saved\s+facts|facts)|my\s+memor(?:y|ies)|"
            r"mer[ae]\s+memor(?:y|ies)|kya\s+yaad\s+hai)$",
            cleaned,
            re.IGNORECASE,
        ):
            return FastPathMatch(
                tool_name="recall_memory",
                arguments={"query": ""},
                label="recall_memory(all)",
            )

        m = re.match(
            r"^(?:what\s+do\s+you\s+remember\s+about|recall(?:\s+memory)?(?:\s+for|\s+about)?|"
            r"search\s+memory\s+(?:for|about)?)\s+(.+)$",
            cleaned,
            re.IGNORECASE,
        )
        if m:
            q = m.group(1).strip().strip('"').strip("'")
            if q:
                return FastPathMatch(
                    tool_name="recall_memory",
                    arguments={"query": q},
                    label=f"recall_memory({q[:30]})",
                )

        m = re.match(
            r"^(?:remember\s+(?:that\s+|this\s*:?\s*)?"
            r"(?!(?:what|where|when|who|how|why|if|do|did)\b)(.+)|"
            r"(?:ye\s+|yeh\s+)?yaad\s+rakh(?:na|o|lo)(?:\s+ki)?\s+(.+))$",
            cleaned,
            re.IGNORECASE,
        )
        if m:
            fact = (m.group(1) or m.group(2) or "").strip().strip('"').strip("'")
            if fact:
                return FastPathMatch(
                    tool_name="remember_fact",
                    arguments={"fact": fact},
                    label="remember_fact",
                )

        m = re.match(
            r"^(?:forget(?:\s+that|\s+about)?|bhool\s+jao)\s+(.+)$",
            cleaned,
            re.IGNORECASE,
        )
        if m:
            target_q = m.group(1).strip().strip('"').strip("'")
            if target_q and target_q.lower() not in {"it", "this", "that"}:
                return FastPathMatch(
                    tool_name="forget_fact",
                    arguments={"query": target_q},
                    label="forget_fact",
                )

        return None

    def _match_close_tab(self, cleaned: str) -> FastPathMatch | None:
        def _normalize_target_part(part: str) -> str:
            cleaned_part = part.strip().strip('"').strip("'")
            if not cleaned_part:
                return ""
            if re.fullmatch(_BROWSERS, cleaned_part, re.IGNORECASE):
                return _canonical_browser(cleaned_part)
            return cleaned_part

        if _CLOSE_THIS_TAB_RE.match(cleaned):
            return FastPathMatch(
                tool_name="close_browser_tab",
                arguments={},
                label="close_browser_tab(active)",
            )

        m = _CLOSE_TAB_IN_BROWSER_RE.match(cleaned)
        if m:
            target = _normalize_target_part(m.group(1))
            args = {"target": target} if target else {}
            return FastPathMatch(
                tool_name="close_browser_tab",
                arguments=args,
                label=f"close_browser_tab({target or 'active'})",
            )

        m = _CLOSE_TARGET_TAB_RE.match(cleaned)
        if m:
            part1 = m.group(1).strip().strip('"').strip("'")
            part2 = m.group(2) or ""
            if part1.lower() in {"the", "active", "current", "this"}:
                part1 = ""
            else:
                part1 = _normalize_target_part(part1)
            part2_norm = _normalize_target_part(part2)
            target = " ".join(p for p in (part1, part2_norm) if p).strip()
            args = {"target": target} if target else {}
            return FastPathMatch(
                tool_name="close_browser_tab",
                arguments=args,
                label=f"close_browser_tab({target or 'active'})",
            )

        return None

    def _match_browser_profile_or_site(self, cleaned: str) -> FastPathMatch | None:
        def _has_forbidden_parts(*parts: str) -> bool:
            combined = " ".join(parts)
            return bool(
                _BLOCKED_VERBS_RE.search(combined)
                or re.search(r"[,;&\n]|\bthen\b|\balso\b|\baur\b|\bfir\b", combined, re.IGNORECASE)
            )

        # 0. "open <browser> in guest mode" / "open <browser> guest"
        m = _BROWSER_GUEST_RE.match(cleaned)
        if m:
            browser = _canonical_browser(m.group(1))
            return FastPathMatch(
                tool_name="open_in_browser",
                arguments={"browser": browser, "profile": "guest"},
                label=f"open_in_browser({browser}, guest)",
            )

        # 1. "open <site> in <browser> with <name> profile"
        m = _BROWSER_SITE_PROFILE_RE.match(cleaned)
        if m:
            url, browser, profile = m.group(1).strip(), _canonical_browser(m.group(2)), m.group(3).strip()
            if not _has_forbidden_parts(url, profile) and not re.search(r"\band\b", url, re.IGNORECASE):
                return FastPathMatch(
                    tool_name="open_in_browser",
                    arguments={"browser": browser, "url": url, "profile": profile},
                    label=f"open_in_browser({browser}, {profile})",
                )

        # 2. "open <browser> and select/with <name> profile" or "open <browser> <name> profile"
        for pat, b_idx, p_idx in (
            (_BROWSER_PROFILE_RE_1, 1, 2),
            (_BROWSER_PROFILE_RE_2, 1, 2),
            (_BROWSER_PROFILE_RE_3, 2, 1),
            (_BROWSER_PROFILE_HINGLISH_RE, 1, 2),
        ):
            m = pat.match(cleaned)
            if m:
                browser = _canonical_browser(m.group(b_idx))
                profile = m.group(p_idx).strip().strip('"').strip("'")
                if profile and not _has_forbidden_parts(profile) and not re.search(r"\band\b", profile, re.IGNORECASE):
                    return FastPathMatch(
                        tool_name="open_in_browser",
                        arguments={"browser": browser, "profile": profile},
                        label=f"open_in_browser({browser}, {profile})",
                    )

        # 3. "open <site> in <browser>" / "<browser> me <site> kholo"
        for pat, site_idx, b_idx in (
            (_SITE_IN_BROWSER_RE, 1, 2),
            (_SITE_IN_BROWSER_HINGLISH_RE, 2, 1),
        ):
            m = pat.match(cleaned)
            if m:
                site = m.group(site_idx).strip().strip('"').strip("'")
                browser = _canonical_browser(m.group(b_idx))
                if (
                    site
                    and not _has_forbidden_parts(site)
                    and not re.search(r"\band\b", site, re.IGNORECASE)
                    and self._is_valid_site_or_url(site)
                ):
                    return FastPathMatch(
                        tool_name="open_in_browser",
                        arguments={"browser": browser, "url": site},
                        label=f"open_in_browser({browser})",
                    )

        m = _SAME_TAB_RE.match(cleaned)
        if m:
            site = m.group(1).strip().strip('"').strip("'")
            if site and not _has_forbidden_parts(site) and self._is_valid_site_or_url(site):
                return FastPathMatch(
                    tool_name="navigate_current_tab",
                    arguments={"url": site},
                    label=f"navigate_current_tab({site})",
                )

        return None

    def _is_valid_site_or_url(self, site: str) -> bool:
        lower = site.lower().strip()
        if lower in WEBSITE_SHORTHANDS or _URL_SCHEME_RE.match(site):
            return True
        if _DOMAIN_RE.match(site):
            host = site.split("/", 1)[0]
            tld = host.rsplit(".", 1)[-1].lower()
            return tld not in _FILE_EXT_TLD_DENYLIST
        return False

    def _has_multistep_or_generative_cue(self, text: str) -> bool:
        if _BLOCKED_CONNECTORS_RE.search(text):
            return True
        if _BLOCKED_VERBS_RE.search(text):
            return True

        # Allow "open vs code" / "vs code kholo" / "open code" without tripping on the word "code"
        stripped = _POLITE_PREFIX_RE.sub("", text.rstrip(".!?").strip()).strip()
        if _OPEN_CODE_ONLY_RE.match(stripped):
            return False

        without_vscode = _VSCODE_PHRASE_RE.sub(" ", text)
        if _CODE_VERB_RE.search(without_vscode):
            return True

        return False

    def _match_search(self, cleaned: str) -> FastPathMatch | None:
        for pattern, engine_idx, query_idx in (
            (_SEARCH_RE_1, 1, 2),
            (_SEARCH_RE_2, 1, 2),
            (_SEARCH_RE_3, 2, 1),
            (_SEARCH_HINGLISH_RE, 1, 2),
        ):
            m = pattern.match(cleaned)
            if m:
                raw_engine = m.group(engine_idx).lower()
                engine = "youtube" if raw_engine == "yt" else raw_engine
                query = m.group(query_idx).strip().strip('"').strip("'")
                if query:
                    return FastPathMatch(
                        tool_name="search_web",
                        arguments={"query": query, "engine": engine},
                        label=f"search_web({engine})",
                    )
        return None

    def _extract_open_target(self, cleaned: str) -> str | None:
        m = _OPEN_PREFIX_RE.match(cleaned)
        if m:
            return m.group(1).strip().strip('"').strip("'")
        m = _OPEN_SUFFIX_RE.match(cleaned)
        if m:
            return m.group(1).strip().strip('"').strip("'")
        return None

    def _route_open_target(self, target: str) -> FastPathMatch | None:
        lower = target.lower().strip()
        trimmed = re.sub(r"\s+(?:folder|directory|app|application|website|site)$", "", lower).strip()

        if trimmed in KNOWN_FOLDERS:
            folder_alias = KNOWN_FOLDERS[trimmed]
            return FastPathMatch(
                tool_name="open_folder",
                arguments={"folder_path": folder_alias},
                label=f"open_folder({folder_alias})",
            )

        if _WINDOWS_PATH_RE.match(target):
            # Defer file paths with common file extensions to LLM
            last_seg = target.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
            if "." in last_seg and last_seg.rsplit(".", 1)[-1].lower() in _FILE_EXT_TLD_DENYLIST:
                return None
            return FastPathMatch(
                tool_name="open_folder",
                arguments={"folder_path": target},
                label=f"open_folder({target})",
            )

        if trimmed in APP_ALIASES:
            return FastPathMatch(
                tool_name="open_app",
                arguments={"app_name": trimmed},
                label=f"open_app({trimmed})",
            )

        if trimmed in WEBSITE_SHORTHANDS:
            return FastPathMatch(
                tool_name="open_website",
                arguments={"url": trimmed},
                label=f"open_website({trimmed})",
            )

        if _URL_SCHEME_RE.match(target):
            return FastPathMatch(
                tool_name="open_website",
                arguments={"url": target},
                label=f"open_website({target})",
            )

        if _DOMAIN_RE.match(target):
            host = target.split("/", 1)[0]
            tld = host.rsplit(".", 1)[-1].lower()
            if tld not in _FILE_EXT_TLD_DENYLIST:
                return FastPathMatch(
                    tool_name="open_website",
                    arguments={"url": target},
                    label=f"open_website({target})",
                )

        # Explicit "<name> app" / "<name> application" routes directly to universal open_app
        if trimmed != lower and trimmed and not any(ch in trimmed for ch in (".", "/", "\\")):
            return FastPathMatch(
                tool_name="open_app",
                arguments={"app_name": trimmed},
                label=f"open_app({trimmed})",
            )

        # Sub-millisecond lookup against already-cached WindowsAppIndex (zero subprocess in Fast-Path)
        app_idx = get_default_app_index()
        if app_idx.is_cached:
            matched_app, _ = app_idx.resolve(trimmed or target)
            if matched_app is not None:
                return FastPathMatch(
                    tool_name="open_app",
                    arguments={"app_name": matched_app.name},
                    label=f"open_app({matched_app.name})",
                )

        return None
