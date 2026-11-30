"""Interactive Rich CLI runner for Vayu (`python -m vayu`)."""

from __future__ import annotations

import sys

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from vayu.config import Settings, get_settings
from vayu.core import diagnostics
from vayu.core.brain import VayuBrain
from vayu.core.diagnostics import GpuResidencyStatus
from vayu.core.types import TurnMetrics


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
) -> None:
    """Display Vayu's startup configuration and GPU residency summary."""
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column()

    ctx_info = f"{settings.NUM_CTX:,}"
    if residency.context_length is not None and residency.context_length != settings.NUM_CTX:
        ctx_info += f" [dim](server reported {residency.context_length:,})[/]"

    think_label = "[magenta]ON[/]" if think_enabled else "[green]OFF (instant TTFT)[/]"

    grid.add_row("Model:", f"[bold white]{settings.MODEL_NAME}[/]")
    grid.add_row("VRAM Residency:", _format_vram_badge(residency))
    grid.add_row("Context Window:", ctx_info)
    grid.add_row("Think Mode:", think_label)
    grid.add_row(
        "Commands:",
        "[dim]/deep <prompt> | /think on|off | /vram | /clear | /exit[/]",
    )

    console.print(Panel(grid, title="[bold cyan]Vayu — Local Desktop AI[/]", border_style="cyan"))
    if residency.warning:
        console.print(f"[yellow]Warning:[/] {residency.warning}")
    if residency.error:
        console.print(f"[red]Diagnostics error:[/] {residency.error}")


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


def _stream_turn(
    console: Console,
    brain: VayuBrain,
    user_text: str,
    *,
    think: bool,
) -> TurnMetrics | None:
    """Stream a single turn live to the terminal and return final TurnMetrics."""
    started_thinking = False
    started_content = False
    metrics: TurnMetrics | None = None

    for event in brain.chat_stream(user_text=user_text, think=think):
        if event.type == "thinking":
            if not started_thinking:
                console.print("\n[dim italic]Thinking:[/]")
                started_thinking = True
            console.print(event.text, end="", style="dim italic", markup=False, highlight=False)
            console.file.flush()
        elif event.type == "content":
            if not started_content:
                prefix = "\n\n" if started_thinking else ""
                console.print(f"{prefix}[bold cyan]Vayu>[/] ", end="")
                started_content = True
            console.print(event.text, end="", markup=False, highlight=False)
            console.file.flush()
        elif event.type == "tool_call" and event.tool_call:
            if not started_content:
                prefix = "\n\n" if started_thinking else ""
                console.print(f"{prefix}[bold cyan]Vayu>[/] ", end="")
                started_content = True
            name = event.tool_call.get("name", "unknown")
            args = event.tool_call.get("arguments", {})
            console.print(f"[yellow][tool_call: {name}({args})][/] ")
        elif event.type == "done":
            metrics = event.metrics

    if started_thinking or started_content:
        console.print()

    return metrics


def _print_turn_footer(
    console: Console,
    metrics: TurnMetrics,
    residency: GpuResidencyStatus,
) -> None:
    """Print a subtle 1-line latency and GPU residency footer after each turn."""
    total_s = metrics.total_ms / 1000.0
    if residency.loaded:
        gpu_tag = f"GPU: {residency.vram_percent:.0f}%"
    elif residency.error:
        gpu_tag = "GPU: unknown"
    else:
        gpu_tag = "GPU: unloaded"

    console.print(
        f"[dim]TTFT: {metrics.ttft_ms:.0f}ms | "
        f"Speed: {metrics.tokens_per_sec:.0f} tok/s | "
        f"Total: {total_s:.2f}s | "
        f"{gpu_tag}[/]"
    )
    if residency.spilled_to_cpu and residency.warning:
        console.print(f"[yellow]Warning:[/] {residency.warning}")


def main() -> int:
    """Run the Vayu interactive CLI."""
    console = Console()
    settings = get_settings()
    brain = VayuBrain(settings=settings)
    default_think = settings.DEFAULT_THINK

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

    _render_startup_panel(console, settings, residency, default_think)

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
            if cmd_lower == "/deep":
                if not arg_stripped:
                    console.print("[yellow]Usage: /deep <prompt>[/]")
                    continue
                prompt = arg_stripped
                turn_think = True
            else:
                console.print(
                    "[yellow]Unknown command.[/] Available: "
                    "/deep <prompt>, /think on|off, /vram, /clear, /exit"
                )
                continue

        try:
            metrics = _stream_turn(console, brain, prompt, think=turn_think)
        except KeyboardInterrupt:
            console.print("\n[yellow]Generation interrupted.[/]")
            continue
        except Exception as exc:
            console.print(f"\n[red]Inference error:[/] {exc}")
            continue

        if metrics is not None:
            live_residency = diagnostics.check_gpu_residency(
                settings.OLLAMA_HOST,
                settings.MODEL_NAME,
            )
            _print_turn_footer(console, metrics, live_residency)

    return 0


if __name__ == "__main__":
    sys.exit(main())
