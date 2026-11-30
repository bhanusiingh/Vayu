"""Sub-50 ms deterministic Fast-Path Router for single-intent Windows commands."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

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

        if self._has_multistep_or_generative_cue(raw):
            return None

        cleaned = raw.rstrip(".!?").strip()
        while True:
            updated = _POLITE_PREFIX_RE.sub("", cleaned).strip()
            if updated == cleaned:
                break
            cleaned = updated

        if not cleaned:
            return None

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

        search_match = self._match_search(cleaned)
        if search_match is not None:
            return search_match

        target = self._extract_open_target(cleaned)
        if target is None:
            return None

        return self._route_open_target(target)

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

        return None
