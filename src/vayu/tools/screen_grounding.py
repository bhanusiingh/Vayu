"""Zero-dependency Windows 11 screen grounding via WinRT OCR and .NET UIAutomationClient."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PIL import Image

from vayu.tools.cursor_control import ensure_dpi_aware, mouse_action
from vayu.tools.desktop_control import get_last_external_window, get_own_vayu_hwnds
from vayu.vision.capture import _create_mss, _grab_region

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _norm_text(text: str) -> str:
    return " ".join(_NON_ALNUM_RE.sub(" ", (text or "").lower()).split())


def _token_overlap_ratio(query: str, candidate: str) -> float:
    q_norm = _norm_text(query)
    c_norm = _norm_text(candidate)
    if not q_norm or not c_norm:
        return 0.0
    if q_norm == c_norm:
        return 1.0
    if q_norm in c_norm:
        return 0.95
    q_tokens = q_norm.split()
    c_tokens = c_norm.split()
    if q_tokens and c_tokens:
        shared = sum(1 for tok in q_tokens if tok in c_tokens)
        tok_ratio = shared / float(max(len(q_tokens), 1))
        seq_ratio = difflib.SequenceMatcher(None, q_norm, c_norm).ratio()
        return max(tok_ratio * 0.9, seq_ratio)
    return difflib.SequenceMatcher(None, q_norm, c_norm).ratio()


def _get_own_window_rects() -> list[tuple[int, int, int, int]]:
    """Return physical pixel rects `(left, top, right, bottom)` for visible Vayu windows."""
    if sys.platform != "win32":
        return []
    ensure_dpi_aware()
    u32 = ctypes.windll.user32
    rects: list[tuple[int, int, int, int]] = []
    for hwnd in get_own_vayu_hwnds():
        h = wintypes.HWND(hwnd)
        if not u32.IsWindow(h) or not u32.IsWindowVisible(h):
            continue
        r = wintypes.RECT()
        if u32.GetWindowRect(h, ctypes.byref(r)):
            rects.append((int(r.left), int(r.top), int(r.right), int(r.bottom)))
    return rects


def _point_in_rects(px: int, py: int, rects: list[tuple[int, int, int, int]]) -> bool:
    for left, top, right, bottom in rects:
        if left <= px <= right and top <= py <= bottom:
            return True
    return False


def _parse_json_output(raw: str) -> Any:
    text = (raw or "").strip()
    if not text:
        return {}
    for idx, ch in enumerate(text):
        if ch in "{[":
            try:
                return json.loads(text[idx:])
            except json.JSONDecodeError:
                continue
    return {}


def _capture_fullres_monitor_png(monitor: int = 1) -> tuple[Path, tuple[int, int, int, int]]:
    """Capture full physical resolution monitor PNG via `mss` without downscaling."""
    ensure_dpi_aware()
    with _create_mss() as sct:
        monitors = sct.monitors
        if not monitors:
            raise RuntimeError("No display monitors detected.")
        idx = monitor if 0 <= monitor < len(monitors) else (1 if len(monitors) > 1 else 0)
        region = monitors[idx]
        img = _grab_region(sct, region)

    tmp = tempfile.NamedTemporaryFile(suffix=".png", prefix="vayu_ocr_", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    img.save(tmp_path, format="PNG")
    bounds = (
        int(region["left"]),
        int(region["top"]),
        int(region["width"]),
        int(region["height"]),
    )
    return tmp_path, bounds


def _run_winrt_ocr_script(
    png_path: Path,
    *,
    run_fn: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    """Run hidden PowerShell `Windows.Media.Ocr.OcrEngine` on `png_path` and parse line/word rects."""
    safe_path = str(png_path).replace("'", "''")
    ps_script = rf"""
$ErrorActionPreference = 'Stop'
$stream = $null
$bmp = $null
try {{
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    [void][Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
    [void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    [void][Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    [void][Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
        $_.Name -eq 'AsTask' -and
        $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    }})[0]
    function Await-WinRT($WinRtTask, $ResultType) {{
        $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
        if (-not $netTask.Wait(9000)) {{ throw 'WinRT OCR timed out.' }}
        return $netTask.Result
    }}
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -eq $engine) {{
        @{{ ok = $false; error = 'OcrEngine unavailable for current Windows profile language.'; lines = @() }} | ConvertTo-Json -Compress
        exit 0
    }}
    $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{safe_path}')) ([Windows.Storage.StorageFile])
    $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bmp = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $res = Await-WinRT ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
    $lines = @()
    foreach ($ln in $res.Lines) {{
        $words = @()
        foreach ($wd in $ln.Words) {{
            $r = $wd.BoundingRect
            $words += @{{
                text = [string]$wd.Text
                x = [int][Math]::Round($r.X)
                y = [int][Math]::Round($r.Y)
                w = [int][Math]::Round($r.Width)
                h = [int][Math]::Round($r.Height)
            }}
        }}
        $lines += @{{ text = [string]$ln.Text; words = $words }}
    }}
    @{{ ok = $true; lines = $lines }} | ConvertTo-Json -Compress -Depth 6
}} catch {{
    @{{ ok = $false; error = $_.Exception.Message; lines = @() }} | ConvertTo-Json -Compress
}} finally {{
    if ($null -ne $bmp) {{ try {{ $bmp.Dispose() }} catch {{}} }}
    if ($null -ne $stream) {{ try {{ $stream.Dispose() }} catch {{}} }}
}}
""".strip()

    runner = run_fn or subprocess.run
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-Command",
        ps_script,
    ]
    proc = runner(
        cmd,
        capture_output=True,
        text=True,
        timeout=12,
        shell=False,
        creationflags=creationflags,
    )
    payload = _parse_json_output(getattr(proc, "stdout", ""))
    if not isinstance(payload, dict):
        return []
    raw_lines = payload.get("lines") or []
    return list(raw_lines) if isinstance(raw_lines, list) else []


def _word_union_box(
    words: list[dict[str, Any]],
    mon_left: int,
    mon_top: int,
) -> dict[str, Any] | None:
    valid = [w for w in words if int(w.get("w", 0)) > 0 and int(w.get("h", 0)) > 0]
    if not valid:
        return None
    left = mon_left + min(int(w["x"]) for w in valid)
    top = mon_top + min(int(w["y"]) for w in valid)
    right = mon_left + max(int(w["x"]) + int(w["w"]) for w in valid)
    bottom = mon_top + max(int(w["y"]) + int(w["h"]) for w in valid)
    width = max(1, right - left)
    height = max(1, bottom - top)
    return {
        "x": left,
        "y": top,
        "w": width,
        "h": height,
        "cx": left + width // 2,
        "cy": top + height // 2,
    }


def _match_line_candidate(query: str, line_entry: dict[str, Any], mon_left: int, mon_top: int) -> dict[str, Any] | None:
    """Match `query` against an OCR line and narrow box onto exact matched contiguous word span."""
    line_text = str(line_entry.get("text") or "").strip()
    if not line_text:
        return None
    raw_words = [w for w in (line_entry.get("words") or []) if isinstance(w, dict)]

    line_box: dict[str, Any] | None = None
    if raw_words:
        line_box = _word_union_box(raw_words, mon_left, mon_top)
    elif all(k in line_entry for k in ("x", "y", "w", "h")):
        lx = mon_left + int(line_entry["x"])
        ly = mon_top + int(line_entry["y"])
        lw = max(1, int(line_entry["w"]))
        lh = max(1, int(line_entry["h"]))
        line_box = {"x": lx, "y": ly, "w": lw, "h": lh, "cx": lx + lw // 2, "cy": ly + lh // 2}

    if line_box is None:
        return None

    q_low = " ".join(query.lower().split())
    q_norm = _norm_text(query)
    if not q_norm:
        return {**line_box, "text": line_text, "tier": 0, "score": 1.0}

    # Try narrowing onto the exact matched contiguous word span inside the line
    best_span_box: dict[str, Any] | None = None
    best_tier = 9
    best_score = 0.0

    q_tokens = q_norm.split()
    n_words = len(raw_words)
    if n_words > 0 and q_tokens:
        max_win = min(n_words, len(q_tokens) + 2)
        min_win = max(1, min(n_words, len(q_tokens)))
        for win_len in range(min_win, max_win + 1):
            for start in range(0, n_words - win_len + 1):
                span = raw_words[start : start + win_len]
                span_raw = " ".join(str(w.get("text") or "").strip() for w in span).strip()
                span_low = span_raw.lower()
                span_norm = _norm_text(span_raw)
                if q_low == span_low or (q_low in span_low and win_len == len(q_tokens)):
                    tier, score = (0, 1.0)
                elif q_norm == span_norm:
                    tier, score = (1, 0.98)
                elif q_norm in span_norm and win_len <= len(q_tokens) + 1:
                    tier, score = (1, 0.92)
                else:
                    ratio = _token_overlap_ratio(query, span_raw)
                    if ratio < 0.72:
                        continue
                    tier, score = (2, ratio)

                if (tier, -score) < (best_tier, -best_score):
                    span_box = _word_union_box(span, mon_left, mon_top)
                    if span_box is not None:
                        best_tier, best_score = tier, score
                        best_span_box = {**span_box, "text": span_raw, "tier": tier, "score": score}

    if best_span_box is not None:
        return best_span_box

    # Whole-line fallback checks
    line_low = " ".join(line_text.lower().split())
    line_norm = _norm_text(line_text)
    if q_low in line_low:
        return {**line_box, "text": line_text, "tier": 0, "score": 0.99}
    if q_norm in line_norm:
        return {**line_box, "text": line_text, "tier": 1, "score": 0.94}
    ratio = _token_overlap_ratio(query, line_text)
    if ratio >= 0.72:
        return {**line_box, "text": line_text, "tier": 2, "score": ratio}
    return None


def find_text_on_screen(
    query: str = "",
    *,
    monitor: int = 1,
    capture_png_fn: Callable[[int], tuple[Path, tuple[int, int, int, int]]] | None = None,
    ocr_runner_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
    own_rects_fn: Callable[[], list[tuple[int, int, int, int]]] | None = None,
) -> list[dict[str, Any]]:
    """Detect on-screen text lines via Windows 11 WinRT OCR, returning physical pixel boxes."""
    tmp_path: Path | None = None
    should_unlink = capture_png_fn is None
    try:
        cap_fn = capture_png_fn or _capture_fullres_monitor_png
        tmp_path, bounds = cap_fn(monitor)
        mon_left, mon_top = int(bounds[0]), int(bounds[1])
        ocr_lines = (ocr_runner_fn or _run_winrt_ocr_script)(tmp_path)
    finally:
        if should_unlink and tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    own_rects = (own_rects_fn or _get_own_window_rects)()
    cleaned_query = " ".join((query or "").strip().split())

    if not cleaned_query:
        all_boxes: list[dict[str, Any]] = []
        for entry in ocr_lines:
            if not isinstance(entry, dict):
                continue
            box = _match_line_candidate("", entry, mon_left, mon_top)
            if box is None:
                continue
            if _point_in_rects(int(box["cx"]), int(box["cy"]), own_rects):
                continue
            all_boxes.append({
                "text": box["text"],
                "x": box["x"],
                "y": box["y"],
                "w": box["w"],
                "h": box["h"],
                "cx": box["cx"],
                "cy": box["cy"],
            })
        return all_boxes

    matches: list[dict[str, Any]] = []
    for entry in ocr_lines:
        if not isinstance(entry, dict):
            continue
        hit = _match_line_candidate(cleaned_query, entry, mon_left, mon_top)
        if hit is None:
            continue
        if _point_in_rects(int(hit["cx"]), int(hit["cy"]), own_rects):
            continue
        matches.append(hit)

    matches.sort(key=lambda m: (int(m["tier"]), -float(m["score"]), int(m["cy"]), int(m["cx"])))
    return [
        {
            "text": m["text"],
            "x": m["x"],
            "y": m["y"],
            "w": m["w"],
            "h": m["h"],
            "cx": m["cx"],
            "cy": m["cy"],
            "score": round(float(m["score"]), 3),
        }
        for m in matches
    ]


def click_screen_text(
    text: str,
    occurrence: int = 1,
    button: str = "left",
    *,
    find_text_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    click_fn: Callable[..., str] | None = None,
) -> str:
    """Locate visible text via Windows 11 WinRT OCR and click its exact bounding-box center."""
    query = " ".join((text or "").strip().split())
    if not query:
        return "Error: Text to click cannot be empty."

    finder = find_text_fn or (lambda q: find_text_on_screen(q))
    try:
        matches = finder(query)
    except Exception as exc:
        return f"Error: Screen OCR capture failed: {exc}"

    if not matches:
        sample_snippets: list[str] = []
        if find_text_fn is None:
            try:
                all_lines = find_text_on_screen("")
                all_texts = [str(item.get("text") or "").strip() for item in all_lines if item.get("text")]
                scored = sorted(
                    all_texts,
                    key=lambda s: -_token_overlap_ratio(query, s),
                )
                sample_snippets = scored[:5]
            except Exception:
                sample_snippets = []
        if sample_snippets:
            return (
                f"Error: Text '{query}' was not found on screen. "
                f"Closest detected snippets: {'; '.join(repr(s) for s in sample_snippets)}."
            )
        return f"Error: Text '{query}' was not found on screen."

    occ = max(1, int(occurrence))
    if occ > len(matches):
        return (
            f"Error: Requested occurrence #{occ} of '{query}', "
            f"but only {len(matches)} match(es) were detected."
        )

    hit = matches[occ - 1]
    clicker = click_fn or mouse_action
    click_msg = clicker(
        action="click",
        x=int(hit["cx"]),
        y=int(hit["cy"]),
        button=button,
        coord_space="pixel",
    )
    return f"Matched text '{hit['text']}' -> {click_msg}"


def _run_uia_control_script(
    name: str,
    window_title: str = "",
    *,
    preferred_hwnd: int = 0,
    run_fn: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    """Query Windows 11 `.NET UIAutomationClient` via hidden DPI-aware PowerShell."""
    safe_win = (window_title or "").strip().replace("'", "''")
    own_pid = os.getpid()
    ps_script = rf"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class VayuUiaDpi {{
    [DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
}}
"@
[void][VayuUiaDpi]::SetProcessDpiAwarenessContext([IntPtr](-4))
$winFilter = '{safe_win}'.ToLowerInvariant()
$prefHwnd = {int(preferred_hwnd)}
$ownPid = {int(own_pid)}
$root = [System.Windows.Automation.AutomationElement]::RootElement
$children = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
$targets = New-Object System.Collections.ArrayList
foreach ($w in $children) {{
    try {{
        $c = $w.Current
        if ($c.ProcessId -eq $ownPid) {{ continue }}
        $cls = [string]$c.ClassName
        if ($cls -in @('Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd')) {{ continue }}
        $title = [string]$c.Name
        $hwnd = [int]$c.NativeWindowHandle
        if (-not $title -and $hwnd -le 0) {{ continue }}
        if ($winFilter -and ($title.ToLowerInvariant().IndexOf($winFilter) -lt 0)) {{ continue }}
        $priority = if ($prefHwnd -gt 0 -and $hwnd -eq $prefHwnd) {{ 0 }} else {{ 1 }}
        [void]$targets.Add([PSCustomObject]@{{ El = $w; Title = $title; Priority = $priority }})
    }} catch {{ continue }}
}}
$ordered = $targets | Sort-Object Priority
$results = @()
foreach ($entry in $ordered) {{
    $winEl = $entry.El
    $winName = $entry.Title
    try {{
        $all = $winEl.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
        $scanned = 0
        foreach ($el in $all) {{
            $scanned++
            if ($scanned -gt 450) {{ break }}
            try {{
                $cur = $el.Current
                $nm = [string]$cur.Name
                $aid = [string]$cur.AutomationId
                if (-not $nm -and -not $aid) {{ continue }}
                $r = $cur.BoundingRectangle
                if ([double]::IsInfinity($r.Width) -or [double]::IsNaN($r.Width) -or $r.Width -le 0 -or $r.Height -le 0) {{ continue }}
                $ct = [string]$cur.ControlType.ProgrammaticName
                $ctShort = $ct -replace '^ControlType\.', ''
                $x = [int][Math]::Round($r.X)
                $y = [int][Math]::Round($r.Y)
                $w = [int][Math]::Round($r.Width)
                $h = [int][Math]::Round($r.Height)
                $results += @{{
                    name = if ($nm) {{ $nm }} else {{ $aid }}
                    automation_id = $aid
                    control_type = $ctShort
                    window_title = $winName
                    x = $x
                    y = $y
                    w = $w
                    h = $h
                    cx = $x + [int]($w / 2)
                    cy = $y + [int]($h / 2)
                }}
            }} catch {{ continue }}
        }}
    }} catch {{ continue }}
    if ($results.Count -ge 150) {{ break }}
}}
@{{ ok = $true; elements = $results }} | ConvertTo-Json -Compress -Depth 4
""".strip()

    runner = run_fn or subprocess.run
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-Command",
        ps_script,
    ]
    proc = runner(
        cmd,
        capture_output=True,
        text=True,
        timeout=8,
        shell=False,
        creationflags=creationflags,
    )
    payload = _parse_json_output(getattr(proc, "stdout", ""))
    if not isinstance(payload, dict):
        return []
    elements = payload.get("elements") or []
    return list(elements) if isinstance(elements, list) else []


def find_ui_control(
    name: str,
    window_title: str = "",
    *,
    uia_runner_fn: Callable[[str, str], list[dict[str, Any]]] | None = None,
    own_rects_fn: Callable[[], list[tuple[int, int, int, int]]] | None = None,
) -> list[dict[str, Any]]:
    """Locate desktop UI controls by accessible name/automation ID via Windows UIAutomation."""
    query = " ".join((name or "").strip().split())
    if not query:
        return []

    pref_hwnd, _ = get_last_external_window()
    if uia_runner_fn is not None:
        raw_elements = uia_runner_fn(query, window_title)
    else:
        raw_elements = _run_uia_control_script(query, window_title, preferred_hwnd=pref_hwnd)

    own_rects = (own_rects_fn or _get_own_window_rects)()
    q_low = query.lower()
    q_norm = _norm_text(query)

    scored_hits: list[tuple[int, float, dict[str, Any]]] = []
    for item in raw_elements:
        if not isinstance(item, dict):
            continue
        el_name = str(item.get("name") or "").strip()
        aid = str(item.get("automation_id") or "").strip()
        cx = int(item.get("cx") or (int(item.get("x", 0)) + max(1, int(item.get("w", 1))) // 2))
        cy = int(item.get("cy") or (int(item.get("y", 0)) + max(1, int(item.get("h", 1))) // 2))
        if _point_in_rects(cx, cy, own_rects):
            continue

        el_low = el_name.lower()
        el_norm = _norm_text(el_name)
        aid_norm = _norm_text(aid)
        if q_low == el_low or (q_norm and q_norm == el_norm) or (q_norm and q_norm == aid_norm):
            tier, score = (0, 1.0)
        elif q_low in el_low or (q_norm and q_norm in el_norm):
            tier, score = (1, 0.92)
        else:
            ratio = max(_token_overlap_ratio(query, el_name), _token_overlap_ratio(query, aid))
            if ratio < 0.72:
                continue
            tier, score = (2, ratio)

        # Slightly prefer interactive buttons over generic containers when scores tie
        ctype = str(item.get("control_type") or "")
        btn_bonus = 0 if "button" in ctype.lower() or "menuitem" in ctype.lower() else 1
        scored_hits.append((
            tier * 2 + btn_bonus,
            -score,
            {
                "name": el_name or aid,
                "control_type": ctype,
                "window_title": str(item.get("window_title") or ""),
                "x": int(item.get("x", 0)),
                "y": int(item.get("y", 0)),
                "w": int(item.get("w", 0)),
                "h": int(item.get("h", 0)),
                "cx": cx,
                "cy": cy,
            },
        ))

    scored_hits.sort(key=lambda tup: (tup[0], tup[1], tup[2]["cy"], tup[2]["cx"]))
    return [item[2] for item in scored_hits]


def click_ui_element(
    name: str,
    window_title: str = "",
    *,
    find_ui_fn: Callable[[str, str], list[dict[str, Any]]] | None = None,
    click_fn: Callable[..., str] | None = None,
) -> str:
    """Locate a UI control (e.g. 'Close', 'Maximize', 'Send') via UIA and click its center."""
    query = " ".join((name or "").strip().split())
    if not query:
        return "Error: UI element name cannot be empty."

    finder = find_ui_fn or find_ui_control
    try:
        hits = finder(query, window_title)
    except Exception as exc:
        return f"Error: Windows UIAutomation query failed: {exc}"

    if not hits:
        scope = f" in window matching '{window_title}'" if window_title.strip() else ""
        return f"Error: UI control '{query}' was not found{scope}."

    hit = hits[0]
    clicker = click_fn or mouse_action
    click_msg = clicker(
        action="click",
        x=int(hit["cx"]),
        y=int(hit["cy"]),
        button="left",
        coord_space="pixel",
    )
    win_label = hit.get("window_title") or window_title or "target window"
    return f"Matched UI control '{hit['name']}' ({hit.get('control_type', 'Control')}) on '{win_label}' -> {click_msg}"
