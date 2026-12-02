"""Interactive Rich CLI runner for Vayu (`python -m vayu`)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import TYPE_CHECKING, Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from vayu.config import Settings, get_settings
from vayu.core import diagnostics
from vayu.core.agent import VayuAgent
from vayu.core.brain import VayuBrain
from vayu.core.diagnostics import GpuResidencyStatus
from vayu.core.fast_path import FastPathRouter
from vayu.core.types import AgentEvent
from vayu.memory.store import MemoryStore
from vayu.tools import ToolRegistry, build_default_registry

if TYPE_CHECKING:
    from vayu.voice.session import VoiceSession


def _safe_glyph(console: Console, glyph: str, fallback: str) -> str:
    """Return Unicode glyph if console encoding supports it, otherwise ASCII fallback."""
    encoding = getattr(console.file, "encoding", None) or "utf-8"
    try:
        glyph.encode(encoding)
        return glyph
    except (UnicodeEncodeError, LookupError):
        return fallback


def _format_vram_badge(residency: GpuResidencyStatus) -> str:
    """Format a compact colored VRAM residency indicator string."""
    if residency.error:
        return "[red]Error[/]"
    if not residency.loaded:
        return "[yellow]Not loaded[/]"
    pct = f"{residency.vram_percent:.1f}%"
    gb = f"{residency.size_vram_gb:.2f}/{residency.size_gb:.2f} GB"
    if residency.is_fully_on_gpu:
        return f"[green]{pct} VRAM ({gb})[/]"
    if residency.size_vram_bytes == 0:
        return f"[red]0.0% VRAM (CPU only, {residency.size_gb:.2f} GB)[/]"
    return f"[yellow]{pct} VRAM ({gb}, CPU spill {residency.cpu_gb:.2f} GB)[/]"


def _render_startup_panel(
    console: Console,
    settings: Settings,
    residency: GpuResidencyStatus,
    think_enabled: bool,
    tool_count: int,
    speak_enabled: bool = False,
) -> None:
    """Display Vayu's startup configuration, tools count, and GPU residency summary."""
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()

    ctx_info = f"{settings.NUM_CTX:,}"
    if residency.context_length is not None and residency.context_length != settings.NUM_CTX:
        ctx_info += f" [dim](server reported {residency.context_length:,})[/]"

    think_label = "[magenta]ON[/]" if think_enabled else "[green]OFF (instant TTFT)[/]"
    speak_label = "[cyan]ON[/]" if speak_enabled else "[dim]OFF[/]"

    grid.add_row("Model:", f"[bold white]{settings.MODEL_NAME}[/]")
    grid.add_row("VRAM Residency:", _format_vram_badge(residency))
    grid.add_row("Context Window:", ctx_info)
    grid.add_row("Think Mode:", think_label)
    grid.add_row("Speak Output:", speak_label)
    grid.add_row("Tools & Router:", f"[cyan]{tool_count} tools + <50ms Fast-Path[/]")
    grid.add_row(
        "Commands:",
        "[dim]/deep | /screen | /screen-hd | /window | /cam | /memory | /remember | /forget | /history | /think on|off | /voice | /ptt | /speak on|off | /tools | /browser-close | /vram | /clear | /exit[/]",
    )

    console.print(Panel(grid, title="[bold cyan]Vayu — Local Desktop AI[/]", border_style="cyan"))
    if residency.warning:
        console.print(f"[yellow]Warning:[/] {residency.warning}")
    if residency.error:
        console.print(f"[red]Diagnostics error:[/] {residency.error}")


def _render_memory_status(console: Console, store: MemoryStore | None) -> None:
    """Print persisted SQLite FTS5 facts and lightweight DB telemetry."""
    if store is None:
        console.print("[dim]Persistent memory is disabled (MEMORY_ENABLED=false).[/]")
        return
    stats = store.get_stats()
    facts = store.list_facts(limit=30)
    if not facts:
        console.print(
            f"[dim]No saved facts yet (sessions: {stats['sessions']}, "
            f"messages: {stats['messages']}, db: {stats['db_size_kb']:.1f} KB).[/]"
        )
        return
    table = Table(
        title=(
            f"Persistent Memory ({stats['active_facts']} facts | "
            f"{stats['messages']} archived msgs | {stats['db_size_kb']:.1f} KB)"
        ),
        border_style="cyan",
    )
    table.add_column("ID", style="bold cyan", justify="right", no_wrap=True)
    table.add_column("Category", no_wrap=True)
    table.add_column("Pin", justify="center", no_wrap=True)
    table.add_column("Fact")
    for row in facts:
        table.add_row(
            str(row["id"]),
            str(row["category"]),
            "Yes" if row["pinned"] else "No",
            str(row["content"]),
        )
    console.print(table)


def _render_history_search(console: Console, store: MemoryStore | None, query: str) -> None:
    """Search archived chat messages via FTS5 and render matching snippets."""
    if store is None:
        console.print("[dim]Persistent memory is disabled.[/]")
        return
    hits = store.search_history(query, limit=8)
    if not hits:
        console.print(f"[dim]No archived chat history matched {query!r}.[/]")
        return
    table = Table(title=f"Archived History Matches for '{query}'", border_style="cyan")
    table.add_column("Session", style="bold cyan", justify="right", no_wrap=True)
    table.add_column("Role", no_wrap=True)
    table.add_column("Content")
    for row in hits:
        snippet = " ".join(str(row["content"]).split())
        if len(snippet) > 160:
            snippet = snippet[:157] + "..."
        table.add_row(str(row["session_id"]), str(row["role"]), snippet)
    console.print(table)


def _render_vram_status(console: Console, residency: GpuResidencyStatus) -> None:
    """Print detailed live `/api/ps` VRAM allocation and GPU residency table."""
    table = Table(title="Ollama /api/ps VRAM Residency", border_style="cyan")
    table.add_column("Metric", style="bold cyan")
    table.add_column("Value")

    table.add_row("Model", residency.model)
    table.add_row("Loaded", "Yes" if residency.loaded else "No")
    table.add_row("Total Size", f"{residency.size_gb:.2f} GB ({residency.size_bytes:,} bytes)")
    table.add_row("VRAM Allocation", f"{residency.size_vram_gb:.2f} GB ({residency.size_vram_bytes:,} bytes)")
    table.add_row("CPU Spill", f"{residency.cpu_gb:.2f} GB ({residency.cpu_bytes:,} bytes)")
    table.add_row("GPU Residency", _format_vram_badge(residency))
    table.add_row(
        "Context Length",
        f"{residency.context_length:,}" if residency.context_length is not None else "N/A",
    )
    console.print(table)
    if residency.warning:
        console.print(f"[yellow]Warning:[/] {residency.warning}")
    if residency.error:
        console.print(f"[red]Error:[/] {residency.error}")


def _render_tools_table(console: Console, registry: ToolRegistry) -> None:
    """Print a Rich table listing all registered tools and confirmation requirements."""
    table = Table(title=f"Registered Vayu Tools ({len(registry)})", border_style="cyan")
    table.add_column("Tool", style="bold cyan", no_wrap=True)
    table.add_column("Confirm", justify="center", no_wrap=True)
    table.add_column("Description")

    for spec in registry.list_specs():
        confirm_badge = "[yellow]Yes[/]" if spec.requires_confirmation else "[green]No[/]"
        table.add_row(spec.name, confirm_badge, spec.description)

    console.print(table)


def _render_audio_devices(console: Console) -> None:
    """Lazy-import audio device enumeration and print detected mics/speakers."""
    from vayu.voice.audio import list_audio_devices

    devices = list_audio_devices()
    table = Table(title=f"Windows Audio Devices ({len(devices)})", border_style="cyan")
    table.add_column("ID", style="bold cyan", justify="right", no_wrap=True)
    table.add_column("Type", no_wrap=True)
    table.add_column("Default", justify="center", no_wrap=True)
    table.add_column("Sample Rate", justify="right", no_wrap=True)
    table.add_column("Device Name")

    for dev in devices:
        roles = []
        if dev.max_input_channels > 0:
            roles.append(f"Mic ({dev.max_input_channels}ch)")
        if dev.max_output_channels > 0:
            roles.append(f"Speaker ({dev.max_output_channels}ch)")
        if not roles:
            continue

        defaults = []
        if dev.is_default_input:
            defaults.append("In")
        if dev.is_default_output:
            defaults.append("Out")

        table.add_row(
            str(dev.index),
            " / ".join(roles),
            "[green]" + "+".join(defaults) + "[/]" if defaults else "[dim]-[/]",
            f"{dev.default_samplerate:.0f} Hz",
            dev.name,
        )

    console.print(table)


def _prompt_tool_confirmation(console: Console, tool_name: str, tool_args: dict[str, Any]) -> bool:
    """Ask the user for interactive confirmation before running a destructive tool."""
    if tool_name == "send_whatsapp_message":
        contact = str(tool_args.get("contact", "")).strip() or "unknown"
        message = str(tool_args.get("message", "")).strip()
        action = "send" if bool(tool_args.get("send", True)) else "draft"
        prompt = f"[yellow][Confirm][/] WhatsApp ({action}) to [bold]{contact}[/]: {message!r} ? [y/N]: "
    else:
        args_str = json.dumps(tool_args, ensure_ascii=False)
        prompt = f"[yellow][Confirm][/] Allow [bold]{tool_name}[/]({args_str}) ? [y/N]: "
    try:
        answer = console.input(prompt)
    except (EOFError, KeyboardInterrupt):
        console.print()
        return False
    return answer.strip().lower() in ("y", "yes")


def _summarize_tool_output(text: str, max_len: int = 120) -> str:
    single_line = " ".join(text.split())
    if len(single_line) <= max_len:
        return single_line
    return single_line[: max_len - 3] + "..."


def _stream_agent_turn(
    console: Console,
    agent: VayuAgent,
    user_text: str,
    *,
    think: bool,
    vision_mode: str | None = None,
    voice_session: VoiceSession | None = None,
    speak_enabled: bool = False,
) -> AgentEvent | None:
    """Run a full agent turn, streaming tokens, tool activity, and optional TTS."""
    if speak_enabled and voice_session is not None:
        events_list: list[AgentEvent] = []

        def _confirm(name: str, args: dict[str, Any]) -> bool:
            return _prompt_tool_confirmation(console, name, args)

        def _capture_events():
            for ev in agent.run_turn(
                user_text=user_text,
                vision_mode=vision_mode,  # type: ignore[arg-type]
                think=think,
                confirm_callback=_confirm,
            ):
                events_list.append(ev)
                yield ev

        voice_session.stream_agent_with_tts(_capture_events(), render_text=True)
        return events_list[-1] if events_list else None

    started_thinking = False
    started_content = False
    done_event: AgentEvent | None = None
    fast_icon = _safe_glyph(console, "⚡", "[FAST]")
    tool_icon = _safe_glyph(console, "🔧", "[TOOL]")
    vision_icon = _safe_glyph(console, "👁️", "[VISION]")

    def _confirm(name: str, args: dict[str, Any]) -> bool:
        return _prompt_tool_confirmation(console, name, args)

    for event in agent.run_turn(
        user_text=user_text,
        vision_mode=vision_mode,  # type: ignore[arg-type]
        think=think,
        confirm_callback=_confirm,
    ):
        if event.type == "vision_capture":
            console.print(f"[dim]{vision_icon} {event.text}[/]", highlight=False)
        elif event.type == "fast_path":
            ms = event.latency_ms if event.latency_ms is not None else 0.0
            console.print(
                f"[dim]{fast_icon} Fast-Path: {event.tool_name} ({ms:.1f}ms)[/]",
                highlight=False,
            )
        elif event.type == "thinking":
            if not started_thinking:
                console.print("\n[dim italic]Thinking:[/]")
                started_thinking = True
            console.print(event.text, end="", style="dim italic", markup=False, highlight=False)
            console.file.flush()
        elif event.type == "tool_start":
            if started_thinking or started_content:
                console.print()
                started_thinking = False
                started_content = False
        elif event.type == "tool_result" and event.tool_result is not None:
            res = event.tool_result
            summary = _summarize_tool_output(res.output or res.error or "")
            color = "yellow" if res.cancelled else ("dim" if res.success else "red")
            console.print(
                f"[{color}]{tool_icon} {event.tool_name} -> {summary}[/]",
                highlight=False,
            )
        elif event.type == "content":
            if not started_content:
                prefix = "\n\n" if started_thinking else ""
                console.print(f"{prefix}[bold cyan]Vayu>[/] ", end="")
                started_content = True
            console.print(event.text, end="", markup=False, highlight=False)
            console.file.flush()
        elif event.type == "done":
            done_event = event

    if started_thinking or started_content:
        console.print()

    return done_event


def _print_turn_footer(
    console: Console,
    done_event: AgentEvent,
    residency: GpuResidencyStatus,
) -> None:
    """Print a subtle 1-line latency and GPU residency footer after each turn."""
    if residency.loaded:
        gpu_tag = f"GPU: {residency.vram_percent:.0f}%"
    elif residency.error:
        gpu_tag = "GPU: unknown"
    else:
        gpu_tag = "GPU: unloaded"

    if done_event.used_fast_path:
        ms = done_event.latency_ms or 0.0
        console.print(f"[dim]Fast-Path: {ms:.1f}ms | {gpu_tag}[/]")
        return

    metrics = done_event.metrics
    if metrics is not None:
        total_s = metrics.total_ms / 1000.0
        console.print(
            f"[dim]TTFT: {metrics.ttft_ms:.0f}ms | "
            f"Speed: {metrics.tokens_per_sec:.0f} tok/s | "
            f"Total: {total_s:.2f}s | "
            f"{gpu_tag}[/]"
        )
    elif done_event.latency_ms is not None:
        console.print(f"[dim]Total: {done_event.latency_ms / 1000.0:.2f}s | {gpu_tag}[/]")

    if residency.spilled_to_cpu and residency.warning:
        console.print(f"[yellow]Warning:[/] {residency.warning}")


def _get_or_create_voice_session(
    voice_session: VoiceSession | None,
    agent: VayuAgent,
    settings: Settings,
    console: Console,
) -> VoiceSession:
    if voice_session is not None:
        return voice_session
    from vayu.voice.session import VoiceSession

    return VoiceSession(agent=agent, settings=settings, console=console)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="vayu", description="Vayu Local Desktop AI")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--voice",
        action="store_true",
        help="Start directly in hands-free Wake-Word + Voice mode.",
    )
    mode_group.add_argument(
        "--ptt",
        action="store_true",
        help="Start directly in Push-to-Talk voice mode.",
    )
    mode_group.add_argument(
        "--hud",
        action="store_true",
        help="Launch Vayu's floating Desktop HUD + Windows System Tray daemon.",
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help="Start the HUD daemon minimized silently in the Windows System Tray (implies --hud).",
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        help="Send QUIT to any already-running Vayu HUD instance, wait cleanly, and start fresh.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the Vayu interactive CLI or Desktop HUD (`--hud` / `--tray`)."""
    args = _parse_args(argv)
    settings = get_settings()

    auto_gui_no_console = (
        not args.voice
        and not args.ptt
        and (getattr(sys, "frozen", False) or (sys.stdin is None and sys.stdout is None))
    )
    if args.hud or args.tray or args.restart or auto_gui_no_console:
        from vayu.ui.app import run_hud_app

        return run_hud_app(
            settings=settings,
            start_minimized=(True if args.tray else None),
            restart=bool(args.restart),
        )

    console = Console()
    memory_store = MemoryStore(settings.MEMORY_DB_PATH) if settings.MEMORY_ENABLED else None
    brain = VayuBrain(settings=settings)
    registry = build_default_registry(settings, memory_store=memory_store)
    browser_controller = getattr(registry, "browser_controller", None)
    agent = VayuAgent(
        brain=brain,
        registry=registry,
        fast_path=FastPathRouter(),
        memory_store=memory_store,
    )
    default_think = settings.DEFAULT_THINK
    speak_enabled = False
    voice_session: VoiceSession | None = None

    try:
        with console.status(f"[cyan]Checking Ollama at {settings.OLLAMA_HOST}...[/]"):
            health = diagnostics.check_ollama_health(settings.OLLAMA_HOST, settings.MODEL_NAME)

        if not health.reachable:
            console.print(f"[red]Startup failed:[/] {health.error}")
            console.print("[dim]Ensure Ollama is running (`ollama serve` or Windows tray app) and retry.[/]")
            return 1

        if not health.model_present:
            console.print(f"[red]Model unavailable:[/] {health.error}")
            return 1

        with console.status(f"[cyan]Warming up {settings.MODEL_NAME} in VRAM (num_ctx={settings.NUM_CTX})...[/]"):
            try:
                residency = brain.warmup()
            except Exception as exc:
                console.print(f"[red]Warmup failed:[/] {exc}")
                return 1
    except (KeyboardInterrupt, EOFError):
        console.print("\n[dim]Startup cancelled. Exiting Vayu.[/]")
        if browser_controller is not None:
            browser_controller.close()
        if memory_store is not None:
            memory_store.close()
        return 0

    _render_startup_panel(
        console,
        settings,
        residency,
        default_think,
        len(registry),
        speak_enabled=speak_enabled,
    )

    try:
        if args.voice:
            voice_session = _get_or_create_voice_session(voice_session, agent, settings, console)
            voice_session.run_hands_free()
            return 0

        if args.ptt:
            voice_session = _get_or_create_voice_session(voice_session, agent, settings, console)
            voice_session.run_push_to_talk()
            return 0

        while True:
            try:
                raw_input = console.input("\n[bold green]You>[/] ")
            except (EOFError, KeyboardInterrupt):
                console.print("\n[dim]Exiting Vayu.[/]")
                break

            text = raw_input.strip()
            if not text:
                continue

            turn_think = default_think
            prompt = text

            if text.startswith("/"):
                cmd, _, arg = text.partition(" ")
                cmd_lower = cmd.lower()
                arg_stripped = arg.strip()

                if cmd_lower in ("/exit", "/quit"):
                    console.print("[dim]Exiting Vayu.[/]")
                    break
                if cmd_lower == "/clear":
                    brain.clear_history()
                    console.print("[dim]Conversation history cleared.[/]")
                    continue
                if cmd_lower == "/tools":
                    _render_tools_table(console, registry)
                    continue
                if cmd_lower == "/browser-close":
                    if browser_controller is not None:
                        msg = browser_controller.control("close")
                        console.print(f"[cyan]{msg}[/]")
                    else:
                        console.print("[dim]No browser controller registered.[/]")
                    continue
                if cmd_lower == "/devices":
                    _render_audio_devices(console)
                    continue
                if cmd_lower == "/voice":
                    voice_session = _get_or_create_voice_session(
                        voice_session, agent, settings, console
                    )
                    voice_session.run_hands_free()
                    continue
                if cmd_lower == "/ptt":
                    voice_session = _get_or_create_voice_session(
                        voice_session, agent, settings, console
                    )
                    voice_session.run_push_to_talk()
                    continue
                if cmd_lower == "/speak":
                    if arg_stripped.lower() == "on":
                        voice_session = _get_or_create_voice_session(
                            voice_session, agent, settings, console
                        )
                        with console.status(
                            f"[cyan]Loading Piper TTS ({settings.TTS_VOICE})...[/]"
                        ):
                            ok = voice_session.tts.preload()
                        if ok:
                            speak_enabled = True
                            console.print("[cyan]Spoken TTS output: ON[/]")
                        else:
                            speak_enabled = False
                            console.print(
                                f"[yellow]TTS unavailable:[/] {voice_session.tts.fallback_reason}"
                            )
                    elif arg_stripped.lower() == "off":
                        speak_enabled = False
                        if voice_session is not None:
                            voice_session.tts.stop()
                        console.print("[dim]Spoken TTS output: OFF[/]")
                    else:
                        state_str = "ON" if speak_enabled else "OFF"
                        console.print(f"[cyan]Usage: /speak on|off (currently: {state_str})[/]")
                    continue
                if cmd_lower == "/vram":
                    live_residency = diagnostics.check_gpu_residency(
                        settings.OLLAMA_HOST,
                        settings.MODEL_NAME,
                    )
                    _render_vram_status(console, live_residency)
                    continue
                if cmd_lower == "/think":
                    if arg_stripped.lower() == "on":
                        default_think = True
                        console.print("[magenta]Default think mode: ON[/]")
                    elif arg_stripped.lower() == "off":
                        default_think = False
                        console.print("[green]Default think mode: OFF[/]")
                    else:
                        state_str = "ON" if default_think else "OFF"
                        console.print(f"[cyan]Usage: /think on|off (currently: {state_str})[/]")
                    continue
                if cmd_lower == "/memory":
                    _render_memory_status(console, memory_store)
                    continue
                if cmd_lower == "/remember":
                    if not arg_stripped:
                        console.print("[yellow]Usage: /remember <fact>[/]")
                        continue
                    if memory_store is None:
                        console.print("[dim]Persistent memory is disabled (MEMORY_ENABLED=false).[/]")
                        continue
                    saved = memory_store.save_fact(arg_stripped, pinned=True)
                    console.print(f"[cyan]Remembered [#{saved['id']}]:[/] {saved['content']}")
                    continue
                if cmd_lower == "/forget":
                    if not arg_stripped:
                        console.print("[yellow]Usage: /forget <id_or_query>[/]")
                        continue
                    if memory_store is None:
                        console.print("[dim]Persistent memory is disabled (MEMORY_ENABLED=false).[/]")
                        continue
                    res = memory_store.forget_fact(arg_stripped)
                    if res["count"] == 0:
                        console.print(f"[dim]No active saved fact matched {arg_stripped!r}.[/]")
                    else:
                        console.print(f"[cyan]Forgot {res['count']} fact(s).[/]")
                    continue
                if cmd_lower == "/history":
                    if not arg_stripped:
                        console.print("[yellow]Usage: /history <query>[/]")
                        continue
                    _render_history_search(console, memory_store, arg_stripped)
                    continue
                if cmd_lower in ("/screen", "/screen-hd", "/window", "/cam"):
                    vision_map = {
                        "/screen": ("screen", "Describe what is on my screen and help if you see an error."),
                        "/screen-hd": (
                            "screen_hd",
                            "Describe what is on my screen in detail and help if you see an error.",
                        ),
                        "/window": ("window", "Describe this active window and help with anything shown."),
                        "/cam": ("webcam", "Describe what you see through the camera."),
                    }
                    turn_vision_mode, default_prompt = vision_map[cmd_lower]
                    if cmd_lower == "/window":
                        import time

                        time.sleep(0.25)
                    prompt = arg_stripped or default_prompt
                elif cmd_lower == "/deep":
                    if not arg_stripped:
                        console.print("[yellow]Usage: /deep <prompt>[/]")
                        continue
                    prompt = arg_stripped
                    turn_think = True
                    turn_vision_mode = None
                else:
                    console.print(
                        "[yellow]Unknown command.[/] Available: "
                        "/deep <prompt>, /screen [q], /screen-hd [q], /window [q], /cam [q], "
                        "/memory, /remember <fact>, /forget <q>, /history <q>, "
                        "/think on|off, /voice, /ptt, /speak on|off, "
                        "/devices, /tools, /browser-close, /vram, /clear, /exit"
                    )
                    continue
            else:
                turn_vision_mode = None

            try:
                done_event = _stream_agent_turn(
                    console,
                    agent,
                    prompt,
                    think=turn_think,
                    vision_mode=turn_vision_mode,
                    voice_session=voice_session,
                    speak_enabled=speak_enabled,
                )
            except KeyboardInterrupt:
                if voice_session is not None:
                    voice_session.tts.stop()
                console.print("\n[yellow]Generation interrupted.[/]")
                continue
            except Exception as exc:
                console.print(f"\n[red]Inference error:[/] {exc}")
                continue

            if done_event is not None:
                live_residency = diagnostics.check_gpu_residency(
                    settings.OLLAMA_HOST,
                    settings.MODEL_NAME,
                )
                _print_turn_footer(console, done_event, live_residency)
    except (KeyboardInterrupt, EOFError):
        console.print("\n[dim]Interrupted. Exiting Vayu.[/]")
        return 0
    finally:
        if browser_controller is not None:
            try:
                browser_controller.close()
            except Exception:
                pass
        if voice_session is not None:
            try:
                voice_session.tts.shutdown()
            except Exception:
                pass
        if memory_store is not None:
            try:
                memory_store.close()
            except Exception:
                pass

    return 0


def _entrypoint() -> int:
    try:
        return main()
    except (KeyboardInterrupt, EOFError):
        return 0


if __name__ == "__main__":
    sys.exit(_entrypoint())
