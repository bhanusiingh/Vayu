"""Multi-step tool-calling Agent Orchestrator backed by Fast-Path, Vision, and VayuBrain."""

from __future__ import annotations

import inspect
import json
import re
import time
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any, Literal

from vayu.core.brain import (
    _XML_RECOVERY_NUDGE,
    VayuBrain,
    is_context_overflow_error,
    is_malformed_tool_xml_error,
)
from vayu.core.fast_path import FastPathRouter
from vayu.core.types import AgentEvent, Message, ToolExecutionResult, TurnMetrics
from vayu.memory.context import MemoryContextBuilder
from vayu.tools.filesystem import precheck_delete_path
from vayu.tools.registry import ToolRegistry
from vayu.tools.safety import requires_tool_confirmation
from vayu.tools.screen_grounding import format_screen_targets_note, scan_screen_targets
from vayu.vision.capture import CapturedImage, VisionSource, capture_by_mode
from vayu.vision.router import VisionRouter

if TYPE_CHECKING:
    from vayu.memory.store import MemoryStore

ConfirmCallback = Callable[[str, dict[str, Any]], bool]
VisionRequestMode = Literal["screen", "screen_hd", "window", "webcam"]

_SCOPED_SCREEN_ACTION_TOOL_NAMES: tuple[str, ...] = (
    "click_target_id",
    "click_screen_text",
    "click_ui_element",
    "mouse_action",
    "write_to_active_textbox",
)
_VISION_SCREEN_ACTION_RE = re.compile(
    r"\b(?:click|clck|tap|press|select|slect|choose|pick|solve|search|type|"
    r"cross\s+icon|close\s+button|close\s+icon|not\s+clicked|click\s+again|"
    r"submit\s+button|check\s*box|radio\s+button|corre\s+answer|answr)\b",
    re.IGNORECASE,
)
_VISION_OS_ACTION_RE = re.compile(
    r"\b(?:create|write|save|open|delete|remove|copy|clipboard|play|"
    r"close\b(?!\s+(?:button|icon))|message|whatsapp|remember|forget|profile|"
    r"banao|likho|kholo|hatao|yaad)\b",
    re.IGNORECASE,
)
_VISION_READONLY_CUE_RE = re.compile(
    r"\b(?:tell\s+me|what(?:'s|\s+is)|which\s+(?:one|option|is)|explain|read|describe)\b",
    re.IGNORECASE,
)
_TOOL_FREE_VISION_FALLBACK_NUDGE = (
    "Tool call XML failed twice. Answer concisely using ONLY the attached image without calling tools."
)
_NEGATED_ACTION_CLAUSE_RE = re.compile(
    r"\b(?:do\s+not|don't|never|without)\s+(?:click|open|select|type|press|touch)\b[^.,;!?]*",
    re.IGNORECASE,
)


def _classify_vision_scope(user_text: str) -> Literal["readonly", "screen_action", "full_tools"]:
    """Determine tool scoping on vision turns: `'readonly'`, `'screen_action'`, or `'full_tools'`."""
    raw = (user_text or "").strip()
    if not raw:
        return "readonly"
    text = " ".join(_NEGATED_ACTION_CLAUSE_RE.sub(" ", raw).split())
    if not text:
        return "readonly"
    has_os = bool(_VISION_OS_ACTION_RE.search(text))
    has_screen_act = bool(_VISION_SCREEN_ACTION_RE.search(text))
    if has_os:
        return "full_tools"
    if has_screen_act:
        # "tell me correct answer" without click/select/choose/solve stays readonly;
        # here _VISION_SCREEN_ACTION_RE already requires explicit action words or click typos.
        if _VISION_READONLY_CUE_RE.search(text) and not re.search(
            r"\b(?:click|clck|tap|press|select|slect|choose|pick|solve|search|type|"
            r"cross\s+icon|close\s+button|close\s+icon|not\s+clicked|click\s+again)\b",
            text,
            re.IGNORECASE,
        ):
            return "readonly"
        return "screen_action"
    return "readonly"


def _vision_requires_tools(user_text: str) -> bool:
    """Return True if a vision turn requires tools (`screen_action` or `full_tools`)."""
    return _classify_vision_scope(user_text) != "readonly"

_SIDE_EFFECT_TOOLS = frozenset(
    {
        "open_in_browser",
        "open_app",
        "open_website",
        "navigate_current_tab",
        "create_browser_profile",
        "write_clipboard",
        "write_to_active_textbox",
        "write_where_i_click",
        "send_whatsapp_message",
        "close_browser_tab",
        "create_and_write_file",
        "append_to_file",
        "delete_path",
        "open_folder",
        "play_youtube_video",
        "toggle_mobile_hotspot",
        "system_toggle",
        "mouse_action",
        "click_target_id",
        "click_screen_text",
        "click_ui_element",
    }
)
_DUPLICATE_SKIP_MSG = (
    "[Duplicate call skipped] Already executed earlier in this turn. "
    "Do not call again; give your final response to the user now."
)


class VayuAgent:
    """Orchestrates Vision capture, Fast-Path routing, multi-step tool loops, and safety confirmations."""

    def __init__(
        self,
        brain: VayuBrain,
        registry: ToolRegistry,
        fast_path: FastPathRouter | None = None,
        *,
        vision_router: VisionRouter | None = None,
        capture_fn: Callable[[VisionSource], CapturedImage] | None = None,
        scan_targets_fn: Callable[[int], list[dict[str, Any]]] | None = None,
        memory_store: MemoryStore | None = None,
        context_builder: MemoryContextBuilder | None = None,
        session_id: int | None = None,
        max_iterations: int = 6,
    ) -> None:
        self.brain = brain
        self.registry = registry
        self.fast_path = fast_path or FastPathRouter()
        self.vision_router = vision_router or VisionRouter()
        self._capture_fn = capture_fn
        self._scan_targets_fn = scan_targets_fn or scan_screen_targets
        self.memory_store = memory_store
        if context_builder is not None:
            self.context_builder = context_builder
        elif memory_store is not None:
            settings = brain.settings
            self.context_builder = MemoryContextBuilder(
                memory_store,
                max_pinned_facts=settings.MEMORY_MAX_PINNED_FACTS,
                max_inject_chars=settings.MEMORY_MAX_INJECT_CHARS,
            )
        else:
            self.context_builder = None
        self.session_id = session_id
        self.max_iterations = max(1, max_iterations)

    def _ensure_session_id(self, *, mode: str = "cli") -> int | None:
        if self.memory_store is None:
            return None
        if self.session_id is None:
            self.session_id = self.memory_store.start_session(mode=mode)
        return self.session_id

    def _log_turn_to_memory(self, user_text: str, assistant_text: str, *, mode: str = "cli") -> None:
        if self.memory_store is None:
            return
        try:
            sid = self._ensure_session_id(mode=mode)
            if sid is None:
                return
            if user_text.strip():
                self.memory_store.log_message(sid, "user", user_text)
            if assistant_text.strip():
                self.memory_store.log_message(sid, "assistant", assistant_text)
        except Exception:
            pass

    def _build_turn_system_context(
        self,
        user_text: str,
        *,
        voice_mode: bool = False,
        session_mode: str = "cli",
    ) -> str | None:
        parts: list[str] = []
        if self.context_builder is not None:
            try:
                sid = self._ensure_session_id(mode=session_mode)
                mem_block = self.context_builder.build_memory_block(
                    user_text,
                    current_session_id=sid,
                )
                if mem_block:
                    parts.append(mem_block)
            except Exception:
                pass
        if voice_mode:
            parts.append(
                "Voice output mode: respond concisely in 1-2 short spoken sentences unless explicitly asked for detailed explanation or code."
            )
        return "\n\n".join(parts) if parts else None

    def _capture_for_mode(
        self,
        mode: VisionRequestMode,
        *,
        click_grid: bool = False,
    ) -> CapturedImage:
        if self._capture_fn is not None:
            base_mode: VisionSource = "screen" if mode == "screen_hd" else mode
            return self._capture_fn(base_mode)
        settings = self.brain.settings
        eff_max_width = max(settings.VISION_MAX_WIDTH, 1280) if click_grid else settings.VISION_MAX_WIDTH
        try:
            params = inspect.signature(capture_by_mode).parameters
        except (TypeError, ValueError):
            params = {}
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        extra_kw: dict[str, Any] = {}
        if click_grid and (accepts_kw or "click_grid" in params):
            extra_kw["click_grid"] = True
        max_h = settings.effective_vision_max_height() if hasattr(settings, "effective_vision_max_height") else None
        if max_h is not None and mode not in ("screen_hd", "webcam") and (accepts_kw or "max_height" in params):
            extra_kw["max_height"] = max_h
        if mode == "screen_hd":
            return capture_by_mode(
                "screen",
                max_width=max(settings.VISION_HD_MAX_WIDTH, 1280) if click_grid else settings.VISION_HD_MAX_WIDTH,
                quality=settings.VISION_JPEG_QUALITY,
                camera_index=settings.VISION_WEBCAM_INDEX,
                webcam_max_width=settings.VISION_WEBCAM_MAX_WIDTH,
                **extra_kw,
            )
        return capture_by_mode(
            mode,
            max_width=eff_max_width,
            quality=settings.VISION_JPEG_QUALITY,
            camera_index=settings.VISION_WEBCAM_INDEX,
            webcam_max_width=settings.VISION_WEBCAM_MAX_WIDTH,
            **extra_kw,
        )

    def run_turn(
        self,
        user_text: str,
        *,
        images: list[str] | None = None,
        vision_mode: VisionRequestMode | None = None,
        think: bool | None = None,
        confirm_callback: ConfirmCallback | None = None,
        voice_mode: bool = False,
        vision_scope_override: Literal["read_only", "readonly", "screen_action", "full_tools"] | None = None,
        fresh_vision_turn: bool = False,
    ) -> Iterator[AgentEvent]:
        """Run a full user turn through Vision capture, Fast-Path, or the multi-step LLM loop."""
        turn_start = time.perf_counter()
        visual_note: str | None = None
        session_mode = "voice" if voice_mode else "cli"

        if images is None:
            detected_mode: VisionRequestMode | None = vision_mode or self.vision_router.detect(user_text)
            if detected_mode is not None:
                use_click_grid = (
                    detected_mode in ("screen", "screen_hd", "window")
                    and self.vision_router.needs_click_grid(user_text)
                )
                try:
                    captured = self._capture_for_mode(detected_mode, click_grid=use_click_grid)
                except Exception as exc:
                    msg = f"Visual capture unavailable ({detected_mode}): {exc}"
                    yield AgentEvent(type="content", text=msg)
                    self._log_turn_to_memory(user_text, msg, mode=session_mode)
                    yield AgentEvent(
                        type="done",
                        latency_ms=round((time.perf_counter() - turn_start) * 1000.0, 2),
                    )
                    return

                images = [captured.base64_jpeg]
                visual_note = (
                    f"[Visual context: {captured.source} capture "
                    f"({captured.width}x{captured.height}) of '{captured.label}']"
                )
                if use_click_grid:
                    visual_note += (
                        "\nCoordinate grid overlay is normalized 0-1000 (x=0 left to 1000 right, "
                        "y=0 top to 1000 bottom). Call click_target_id(target_id=N) FIRST when a "
                        "numbered target matches, or click_screen_text(text=...) / click_ui_element(name=..., window_title=...). "
                        "Only use mouse_action(x, y, coord_space='norm1000') for unlabeled graphics. "
                        "NEVER call read_active_textbox, read_selected_text, or take_screenshot to inspect this image."
                    )
                yield AgentEvent(
                    type="vision_capture",
                    text=(
                        f"Captured {captured.source} "
                        f"({captured.width}x{captured.height}, {captured.size_kb:.1f} KB, "
                        f"{captured.capture_ms:.0f}ms)"
                    ),
                    latency_ms=captured.capture_ms,
                    vision_source=captured.source,
                )

        # Skip fast-path when images are attached or /deep explicit reasoning is forced
        if not images and think is not True:
            match = self.fast_path.match(user_text)
            if match is not None:
                result = self._execute_with_confirmation(
                    tool_name=match.tool_name,
                    tool_args=match.arguments,
                    confirm_callback=confirm_callback,
                )
                elapsed_ms = round((time.perf_counter() - turn_start) * 1000.0, 2)
                reply_text = result.output if result.success else (result.error or result.output)

                self.brain.add_message(Message(role="user", content=user_text))
                self.brain.add_message(Message(role="assistant", content=reply_text))
                self._log_turn_to_memory(user_text, reply_text, mode=session_mode)

                yield AgentEvent(
                    type="fast_path",
                    text=match.label,
                    tool_name=match.tool_name,
                    tool_args=match.arguments,
                    tool_result=result,
                    latency_ms=elapsed_ms,
                    used_fast_path=True,
                )
                yield AgentEvent(
                    type="content",
                    text=reply_text,
                    used_fast_path=True,
                )
                yield AgentEvent(
                    type="done",
                    latency_ms=elapsed_ms,
                    used_fast_path=True,
                )
                return

        # Pure visual Q&A passes empty tools (`[]`); screen actions pass 5 scoped tools + target map
        if images:
            if vision_scope_override is not None:
                norm_ov = vision_scope_override.strip().lower()
                vision_scope: Literal["readonly", "screen_action", "full_tools"] = (
                    "readonly" if norm_ov in ("read_only", "readonly") else (
                        "screen_action" if norm_ov == "screen_action" else "full_tools"
                    )
                )
            else:
                vision_scope = _classify_vision_scope(user_text)
        else:
            vision_scope = "full_tools"

        targets_context: str | None = None
        if images and vision_scope == "readonly":
            ollama_tools: list[dict[str, Any]] | None = []
        elif images and vision_scope == "screen_action":
            include_chrome = any(
                k in user_text.lower()
                for k in ("tab", "url", "address", "bookmark", "close", "minimize", "maximize", "window")
            )
            scanned: list[dict[str, Any]] = []
            try:
                scan_params = inspect.signature(self._scan_targets_fn).parameters
                if "include_chrome" in scan_params:
                    scanned = self._scan_targets_fn(55, include_chrome=include_chrome)
                else:
                    scanned = self._scan_targets_fn(55)
            except Exception:
                scanned = []
            targets_note = format_screen_targets_note(scanned)
            if targets_note:
                targets_context = targets_note
            scoped = self.registry.to_ollama_tools(_SCOPED_SCREEN_ACTION_TOOL_NAMES)
            ollama_tools = scoped if scoped else (self.registry.to_ollama_tools() or None)
        else:
            ollama_tools = self.registry.to_ollama_tools() or None

        # Never expose read_active_textbox (Ctrl+A / Ctrl+C) when a visual screenshot is attached
        if images and ollama_tools:
            ollama_tools = [
                t
                for t in ollama_tools
                if str((t.get("function") or {}).get("name") or "") != "read_active_textbox"
            ]

        extra_system_context = self._build_turn_system_context(
            user_text,
            voice_mode=voice_mode,
            session_mode=session_mode,
        )
        if targets_context:
            extra_system_context = (
                f"{extra_system_context}\n\n{targets_context}".strip()
                if extra_system_context
                else targets_context
            )

        last_metrics: TurnMetrics | None = None
        had_pending_tools = False
        executed_calls: set[tuple[str, str]] = set()
        executed_side_effects: set[str] = set()
        browser_control_not_open = False
        reply_parts: list[str] = []

        for iteration in range(self.max_iterations):
            turn_tool_calls: list[dict[str, Any]] = []
            xml_retried = False
            ctx_retried = False
            tool_free_fallback_used = False
            while True:
                turn_tool_calls.clear()
                ctx = extra_system_context
                if tool_free_fallback_used:
                    ctx = (
                        f"{extra_system_context}\n\n{_TOOL_FREE_VISION_FALLBACK_NUDGE}".strip()
                        if extra_system_context
                        else _TOOL_FREE_VISION_FALLBACK_NUDGE
                    )
                elif xml_retried:
                    ctx = (
                        f"{extra_system_context}\n\n{_XML_RECOVERY_NUDGE}".strip()
                        if extra_system_context
                        else _XML_RECOVERY_NUDGE
                    )
                if iteration == 0:
                    chat_kwargs: dict[str, Any] = {
                        "user_text": user_text,
                        "images": images,
                        "tools": ollama_tools,
                        "think": think,
                        "fresh_turn": fresh_vision_turn,
                    }
                    if visual_note is not None:
                        chat_kwargs["visual_note"] = visual_note
                    if ctx is not None:
                        chat_kwargs["extra_system_context"] = ctx
                    stream = self.brain.chat_stream(**chat_kwargs)
                else:
                    cont_kwargs: dict[str, Any] = {
                        "tools": ollama_tools,
                        "think": think,
                        "fresh_turn": fresh_vision_turn,
                    }
                    if ctx is not None:
                        cont_kwargs["extra_system_context"] = ctx
                    stream = self.brain.continue_stream(**cont_kwargs)

                try:
                    for event in stream:
                        if event.type == "thinking":
                            yield AgentEvent(type="thinking", text=event.text)
                        elif event.type == "content":
                            reply_parts.append(event.text)
                            yield AgentEvent(type="content", text=event.text)
                        elif event.type == "tool_call" and event.tool_call is not None:
                            turn_tool_calls.append(event.tool_call)
                        elif event.type == "done":
                            last_metrics = event.metrics
                    break
                except Exception as exc:
                    if not ctx_retried and not getattr(exc, "_vayu_ctx_retried", False) and is_context_overflow_error(exc):
                        ctx_retried = True
                        self.brain.clear_history()
                        continue
                    if is_malformed_tool_xml_error(exc):
                        if not xml_retried and not getattr(exc, "_vayu_xml_retried", False):
                            xml_retried = True
                            continue
                        if images and ollama_tools and not tool_free_fallback_used:
                            tool_free_fallback_used = True
                            ollama_tools = []
                            continue
                    raise

            if not turn_tool_calls:
                had_pending_tools = False
                break

            had_pending_tools = True
            executed_this_iter = 0
            redundant_side_effect_hit = False

            for tc in turn_tool_calls:
                tool_name = str(tc.get("name", ""))
                tool_args = dict(tc.get("arguments") or {})
                call_key = (tool_name, json.dumps(tool_args, sort_keys=True, default=str))

                if call_key in executed_calls:
                    self.brain.add_message(
                        Message(role="tool", tool_name=tool_name, content=_DUPLICATE_SKIP_MSG)
                    )
                    if tool_name in _SIDE_EFFECT_TOOLS:
                        redundant_side_effect_hit = True
                    continue

                if browser_control_not_open and tool_name in ("open_in_browser", "browser_control"):
                    loop_msg = (
                        "[Loop prevented] Vayu Playwright browser is not currently open. "
                        "Explain this to the user directly."
                    )
                    self.brain.add_message(
                        Message(role="tool", tool_name=tool_name, content=loop_msg)
                    )
                    redundant_side_effect_hit = True
                    continue

                if iteration > 0 and tool_name in (
                    "open_in_browser",
                    "open_app",
                    "open_website",
                    "send_whatsapp_message",
                    "write_clipboard",
                    "write_to_active_textbox",
                ) and tool_name in executed_side_effects:
                    self.brain.add_message(
                        Message(role="tool", tool_name=tool_name, content=_DUPLICATE_SKIP_MSG)
                    )
                    redundant_side_effect_hit = True
                    continue

                executed_calls.add(call_key)
                executed_this_iter += 1

                yield AgentEvent(
                    type="tool_start",
                    tool_name=tool_name,
                    tool_args=tool_args,
                )

                result = self._execute_with_confirmation(
                    tool_name=tool_name,
                    tool_args=tool_args,
                    confirm_callback=confirm_callback,
                )
                yield AgentEvent(
                    type="tool_result",
                    tool_name=tool_name,
                    tool_args=tool_args,
                    tool_result=result,
                )

                tool_output = result.output if result.output else (result.error or "")
                self.brain.add_message(
                    Message(role="tool", tool_name=tool_name, content=tool_output)
                )

                if tool_name in _SIDE_EFFECT_TOOLS and result.success:
                    executed_side_effects.add(tool_name)
                if tool_name == "browser_control" and (
                    "not currently open" in tool_output.lower()
                    or "no active vayu browser" in tool_output.lower()
                ):
                    browser_control_not_open = True

            if executed_this_iter == 0 or redundant_side_effect_hit:
                # Immediately exit tool loop and force one final text-only completion
                break

        # Wrap up with final text-only completion when loop stopped after tool calls
        if had_pending_tools:
            cont_kwargs = {"tools": None, "think": think}
            if extra_system_context is not None:
                cont_kwargs["extra_system_context"] = extra_system_context
            for event in self.brain.continue_stream(**cont_kwargs):
                if event.type == "thinking":
                    yield AgentEvent(type="thinking", text=event.text)
                elif event.type == "content":
                    reply_parts.append(event.text)
                    yield AgentEvent(type="content", text=event.text)
                elif event.type == "done":
                    last_metrics = event.metrics

        final_reply = "".join(reply_parts)
        self._log_turn_to_memory(user_text, final_reply, mode=session_mode)

        total_elapsed_ms = round((time.perf_counter() - turn_start) * 1000.0, 2)
        yield AgentEvent(
            type="done",
            metrics=last_metrics,
            latency_ms=total_elapsed_ms,
            used_fast_path=False,
        )

    def _execute_with_confirmation(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        confirm_callback: ConfirmCallback | None,
    ) -> ToolExecutionResult:
        # Enforce hardened deletion shield BEFORE asking the user for confirmation
        if tool_name == "delete_path":
            ok, _resolved, reason = precheck_delete_path(str(tool_args.get("path", "")))
            if not ok:
                return ToolExecutionResult(
                    tool_name=tool_name,
                    success=False,
                    output=reason,
                    error=reason,
                )

        if self.registry.requires_confirmation(tool_name) or requires_tool_confirmation(
            tool_name, tool_args
        ):
            allowed = confirm_callback(tool_name, tool_args) if confirm_callback is not None else False
            if not allowed:
                return ToolExecutionResult(
                    tool_name=tool_name,
                    success=False,
                    cancelled=True,
                    output="Action cancelled by user.",
                    error="Action cancelled by user.",
                )

        return self.registry.execute(tool_name, tool_args)
