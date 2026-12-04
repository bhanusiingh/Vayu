"""Zero-dependency Windows 11 screen grounding via WinRT OCR and .NET UIAutomationClient."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import difflib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, ImageStat

from vayu.tools.cursor_control import ensure_dpi_aware, mouse_action
from vayu.tools.desktop_control import (
    VK_CONTROL,
    VK_RETURN,
    VK_V,
    get_last_external_window,
    get_own_vayu_hwnds,
    safe_clipboard_get,
    safe_clipboard_set,
    send_key_combo,
)
from vayu.vision.capture import _create_mss, _grab_region

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_OPTION_PREFIX_RE = re.compile(
    r"^\s*(?:option\s+)?([a-d])(?:\s*[.):\-]\s*|\s+)(.*)$",
    re.IGNORECASE,
)
_DARK_LUMA_THRESHOLD = 135.0
_OCR_UPSCALE_MAX_DIM = 8000


def _norm_text(text: str) -> str:
    return " ".join(_NON_ALNUM_RE.sub(" ", (text or "").lower()).split())


def _fuzzy_token_similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _fuzzy_token_overlap(q_tokens: list[str], c_tokens: list[str]) -> float:
    """Order-aware and typo-tolerant token overlap ratio in [0.0, 1.0]."""
    if not q_tokens or not c_tokens:
        return 0.0
    total = 0.0
    for qt in q_tokens:
        if qt in c_tokens:
            total += 1.0
            continue
        best = max(_fuzzy_token_similarity(qt, ct) for ct in c_tokens)
        total += best if best >= 0.72 else 0.0
    return total / float(len(q_tokens))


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
        tok_ratio = _fuzzy_token_overlap(q_tokens, c_tokens)
        seq_ratio = difflib.SequenceMatcher(None, q_norm, c_norm).ratio()
        return max(tok_ratio * 0.96, seq_ratio)
    return difflib.SequenceMatcher(None, q_norm, c_norm).ratio()


def _get_own_window_rects() -> list[tuple[int, int, int, int]]:
    """Return physical pixel rects `(left, top, right, bottom)` for visible Vayu windows."""
    if sys.platform != "win32":
        return []
    ensure_dpi_aware()
    u32 = ctypes.windll.user32
    u32.IsWindow.argtypes = [wintypes.HWND]
    u32.IsWindow.restype = wintypes.BOOL
    u32.IsWindowVisible.argtypes = [wintypes.HWND]
    u32.IsWindowVisible.restype = wintypes.BOOL
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.GetWindowRect.restype = wintypes.BOOL

    own_hwnds: set[int] = set(get_own_vayu_hwnds())
    own_pid = os.getpid()

    try:
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _collect(hwnd: int, _lparam: int) -> bool:
            h = wintypes.HWND(hwnd)
            if u32.IsWindowVisible(h):
                pid = wintypes.DWORD(0)
                u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if pid.value and int(pid.value) == own_pid:
                    own_hwnds.add(int(hwnd))
            return True

        u32.EnumWindows(enum_proc_type(_collect), 0)
    except Exception:
        pass

    rects: list[tuple[int, int, int, int]] = []
    seen: set[tuple[int, int, int, int]] = set()
    for hwnd in own_hwnds:
        h = wintypes.HWND(int(hwnd))
        if not u32.IsWindow(h) or not u32.IsWindowVisible(h):
            continue
        r = wintypes.RECT()
        if u32.GetWindowRect(h, ctypes.byref(r)):
            box = (int(r.left), int(r.top), int(r.right), int(r.bottom))
            if box[2] > box[0] and box[3] > box[1] and box not in seen:
                seen.add(box)
                rects.append(box)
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


def _inspect_luma_and_build_dark_png(
    png_path: Path,
    *,
    max_dim: int = _OCR_UPSCALE_MAX_DIM,
) -> tuple[float, Path | None, float]:
    """Inspect mean image luminance and write an inverted + autocontrast + 2x upscaled PNG copy."""
    try:
        with Image.open(png_path) as raw_img:
            rgb = raw_img.convert("RGB")
            mean_luma = float(ImageStat.Stat(rgb.convert("L")).mean[0])
            w, h = rgb.size
            largest = max(1, w, h)
            scale = min(2.0, float(max_dim) / float(largest))
            if scale < 1.0:
                scale = 1.0
            enhanced = ImageOps.autocontrast(ImageOps.invert(rgb), cutoff=2)
            if scale > 1.01:
                new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
                enhanced = enhanced.resize(new_size, Image.Resampling.LANCZOS)
            tmp = tempfile.NamedTemporaryFile(suffix=".png", prefix="vayu_ocr_dark_", delete=False)
            enh_path = Path(tmp.name)
            tmp.close()
            enhanced.save(enh_path, format="PNG")
            return mean_luma, enh_path, scale
    except Exception:
        return (255.0, None, 1.0)


def _rescale_ocr_lines(lines: list[dict[str, Any]], scale: float) -> list[dict[str, Any]]:
    """Divide upscaled WinRT OCR bounding boxes back to original monitor pixel scale."""
    if scale <= 0 or abs(scale - 1.0) < 1e-6:
        return lines

    def _scale_box(entry: dict[str, Any]) -> dict[str, Any]:
        out = dict(entry)
        for coord_key in ("x", "y"):
            if coord_key in out and out[coord_key] is not None:
                out[coord_key] = int(round(float(out[coord_key]) / scale))
        for dim_key in ("w", "h"):
            if dim_key in out and out[dim_key] is not None:
                out[dim_key] = max(1, int(round(float(out[dim_key]) / scale)))
        return out

    scaled: list[dict[str, Any]] = []
    for entry in lines:
        if not isinstance(entry, dict):
            continue
        item = _scale_box(entry) if all(k in entry for k in ("x", "y", "w", "h")) else dict(entry)
        raw_words = entry.get("words")
        if isinstance(raw_words, list):
            item["words"] = [_scale_box(w) for w in raw_words if isinstance(w, dict)]
        scaled.append(item)
    return scaled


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
    [void][Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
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
        $langs = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
        if ($null -ne $langs -and $langs.Count -gt 0) {{
            $pref = $langs | Where-Object {{ $_.LanguageTag -like 'en-*' }} | Select-Object -First 1
            if ($null -eq $pref) {{ $pref = $langs[0] }}
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($pref)
        }}
    }}
    if ($null -eq $engine) {{
        @{{ ok = $false; error = 'No Windows OCR recognizer language pack is installed (install an English OCR pack in Windows Language settings).'; lines = @() }} | ConvertTo-Json -Compress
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
    if payload.get("ok") is False:
        err = str(payload.get("error") or "").strip()
        if err:
            raise RuntimeError(err)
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


def _first_matched_line_box(
    words: list[dict[str, Any]],
    mon_left: int,
    mon_top: int,
) -> dict[str, Any] | None:
    """Click target box focused squarely on the first matched line's word span."""
    if not words:
        return None
    first_line = min(int(w.get("line_idx", 0)) for w in words)
    first_line_words = [w for w in words if int(w.get("line_idx", 0)) == first_line]
    return _word_union_box(first_line_words, mon_left, mon_top)


def _extract_visible_lines_and_words(
    ocr_lines: list[dict[str, Any]],
    mon_left: int,
    mon_top: int,
    own_rects: list[tuple[int, int, int, int]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Filter out Vayu's own windows and sort lines & flattened words top-to-bottom, left-to-right."""
    line_records: list[dict[str, Any]] = []
    for entry in ocr_lines:
        if not isinstance(entry, dict):
            continue
        line_text = " ".join(str(entry.get("text") or "").strip().split())
        raw_words = [w for w in (entry.get("words") or []) if isinstance(w, dict)]
        visible_words: list[dict[str, Any]] = []

        for w in raw_words:
            ww = int(w.get("w", 0))
            wh = int(w.get("h", 0))
            if ww <= 0 or wh <= 0:
                continue
            wx = int(w.get("x", 0))
            wy = int(w.get("y", 0))
            cx = mon_left + wx + ww // 2
            cy = mon_top + wy + wh // 2
            if _point_in_rects(cx, cy, own_rects):
                continue
            w_text = str(w.get("text") or "").strip()
            if w_text:
                visible_words.append({"text": w_text, "x": wx, "y": wy, "w": ww, "h": wh})

        if not visible_words and all(k in entry for k in ("x", "y", "w", "h")) and line_text:
            lx = int(entry["x"])
            ly = int(entry["y"])
            lw = max(1, int(entry["w"]))
            lh = max(1, int(entry["h"]))
            if not _point_in_rects(mon_left + lx + lw // 2, mon_top + ly + lh // 2, own_rects):
                visible_words.append({"text": line_text, "x": lx, "y": ly, "w": lw, "h": lh})

        if not visible_words:
            continue

        visible_words.sort(key=lambda w: int(w["x"]))
        box = _word_union_box(visible_words, mon_left, mon_top)
        if box is None:
            continue
        rebuilt_text = " ".join(str(w["text"]) for w in visible_words)
        line_records.append(
            {
                **box,
                "text": line_text if len(visible_words) == len(raw_words) and line_text else rebuilt_text,
                "words": visible_words,
            }
        )

    line_records.sort(key=lambda ln: (int(ln["y"]), int(ln["x"])))

    flat_words: list[dict[str, Any]] = []
    for l_idx, ln in enumerate(line_records):
        for w in ln["words"]:
            flat_words.append(
                {
                    **w,
                    "line_idx": l_idx,
                    "line_y": int(ln["y"]),
                }
            )
    return line_records, flat_words


def _words_vertically_contiguous(words: list[dict[str, Any]]) -> bool:
    """Prevent cross-line matching from bridging separate options or distant page blocks."""
    if len(words) <= 1:
        return True
    for a, b in zip(words, words[1:]):
        if int(a["line_idx"]) != int(b["line_idx"]):
            h_ref = max(int(a.get("h", 16)), int(b.get("h", 16)), 12)
            top_diff = abs(int(b["y"]) - int(a["y"]))
            if top_diff > max(2.6 * h_ref, 42):
                return False
    return True


def _span_f1_score(q_tokens: list[str], c_tokens: list[str]) -> float:
    """Symmetric F1 token overlap score preventing large noisy windows from beating tight matches."""
    if not q_tokens or not c_tokens:
        return 0.0
    matched_q = 0.0
    for qt in q_tokens:
        best = 1.0 if qt in c_tokens else max(_fuzzy_token_similarity(qt, ct) for ct in c_tokens)
        if best >= 0.72:
            matched_q += best
    recall = matched_q / float(len(q_tokens))
    precision = min(1.0, matched_q / float(len(c_tokens)))
    if recall + precision <= 0.0:
        return 0.0
    return (2.0 * precision * recall) / (precision + recall)


def _trim_token_slice(
    q_tokens: list[str],
    raw_stream_tokens: list[str],
    start_tok: int,
    end_tok: int,
) -> tuple[int, int]:
    """Strip leading and trailing unmatched words from a candidate span before computing click box."""
    q_set = set(q_tokens)

    def _matches_query(tok: str) -> bool:
        return tok in q_set or max(_fuzzy_token_similarity(qt, tok) for qt in q_tokens) >= 0.72

    s, e = start_tok, end_tok
    while s < e and not _matches_query(raw_stream_tokens[s]):
        s += 1
    while e > s and not _matches_query(raw_stream_tokens[e - 1]):
        e -= 1
    return s, e


def _build_token_stream(flat_words: list[dict[str, Any]]) -> list[tuple[str, int]]:
    stream: list[tuple[str, int]] = []
    for idx, word in enumerate(flat_words):
        sub_tokens = _norm_text(str(word.get("text") or "")).split()
        for tok in sub_tokens:
            stream.append((tok, idx))
    return stream


def _span_words_for_token_slice(
    flat_words: list[dict[str, Any]],
    token_stream: list[tuple[str, int]],
    start_tok: int,
    end_tok: int,
) -> list[dict[str, Any]]:
    word_indices = sorted({token_stream[i][1] for i in range(start_tok, end_tok)})
    return [flat_words[wi] for wi in word_indices]


def _make_hit(
    words: list[dict[str, Any]],
    mon_left: int,
    mon_top: int,
    *,
    tier: int,
    score: float,
    display_text: str | None = None,
) -> dict[str, Any] | None:
    box = _first_matched_line_box(words, mon_left, mon_top)
    if box is None:
        return None
    full_span_text = display_text or " ".join(str(w.get("text") or "").strip() for w in words).strip()
    return {
        **box,
        "text": full_span_text,
        "tier": tier,
        "score": float(score),
    }


def _dedupe_hits(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    hits.sort(key=lambda m: (int(m["tier"]), -float(m["score"]), int(m["cy"]), int(m["cx"])))
    deduped: list[dict[str, Any]] = []
    for hit in hits:
        duplicate = False
        for kept in deduped:
            same_y = abs(int(hit["cy"]) - int(kept["cy"])) <= 16
            horiz_close = abs(int(hit["cx"]) - int(kept["cx"])) <= max(40, min(int(hit["w"]), int(kept["w"])) // 2)
            if same_y and horiz_close:
                duplicate = True
                break
        if not duplicate:
            deduped.append(hit)
    return deduped


def _match_query_across_words(
    query: str,
    flat_words: list[dict[str, Any]],
    mon_left: int,
    mon_top: int,
) -> list[dict[str, Any]]:
    q_low = " ".join(query.lower().split())
    q_tokens = _norm_text(query).split()
    if not flat_words or not q_tokens:
        return []

    token_stream = _build_token_stream(flat_words)
    if not token_stream:
        return []

    raw_stream_tokens = [tok for tok, _wi in token_stream]
    n_tok = len(token_stream)
    q_len = len(q_tokens)
    hits: list[dict[str, Any]] = []

    # Tier 0: Exact contiguous normalized token match (works both within a line and across wrapped lines)
    if n_tok >= q_len:
        for s in range(0, n_tok - q_len + 1):
            if raw_stream_tokens[s : s + q_len] != q_tokens:
                continue
            span_words = _span_words_for_token_slice(flat_words, token_stream, s, s + q_len)
            if not _words_vertically_contiguous(span_words):
                continue
            span_raw = " ".join(str(w["text"]) for w in span_words)
            span_low = span_raw.lower()
            exact_case = q_low == span_low or (q_low in span_low and len(q_tokens) >= 1)
            hit = _make_hit(
                span_words,
                mon_left,
                mon_top,
                tier=0,
                score=1.0 if exact_case else 0.98,
                display_text=span_raw,
            )
            if hit is not None:
                hits.append(hit)

    if hits:
        return _dedupe_hits(hits)

    # Tier 1: Fuzzy full-query contiguous token window (tolerates minor OCR punctuation/char slips)
    min_win = max(1, q_len - 1)
    max_win = min(n_tok, q_len + 2)
    q_tok_set = set(q_tokens)
    for win_len in range(min_win, max_win + 1):
        for s in range(0, n_tok - win_len + 1):
            win_toks = raw_stream_tokens[s : s + win_len]
            # Fast lexical gate before fuzzy scoring
            if not (q_tok_set.intersection(win_toks) or any(_fuzzy_token_similarity(q_tokens[0], wt) >= 0.78 for wt in win_toks)):
                continue
            ts, te = _trim_token_slice(q_tokens, raw_stream_tokens, s, s + win_len)
            if te <= ts:
                continue
            trimmed_toks = raw_stream_tokens[ts:te]
            ratio = _span_f1_score(q_tokens, trimmed_toks)
            if ratio < 0.78:
                continue
            span_words = _span_words_for_token_slice(flat_words, token_stream, ts, te)
            if not _words_vertically_contiguous(span_words):
                continue
            hit = _make_hit(span_words, mon_left, mon_top, tier=1, score=min(0.95, ratio))
            if hit is not None:
                hits.append(hit)

    if hits:
        return _dedupe_hits(hits)

    # Tier 2: Anchor prefix / 3-5 word sub-span fallback for long wrapped options
    if q_len >= 4:
        for sub_len in range(min(5, q_len - 1), 2, -1):
            for offset in range(0, q_len - sub_len + 1):
                sub_q = q_tokens[offset : offset + sub_len]
                sub_set = set(sub_q)
                prefix_bonus = 0.02 if offset == 0 else 0.0
                for s in range(0, n_tok - sub_len + 1):
                    win_toks = raw_stream_tokens[s : s + sub_len]
                    if not (sub_set.intersection(win_toks) or _fuzzy_token_similarity(sub_q[0], win_toks[0]) >= 0.8):
                        continue
                    ts, te = _trim_token_slice(sub_q, raw_stream_tokens, s, s + sub_len)
                    if te <= ts:
                        continue
                    trimmed_toks = raw_stream_tokens[ts:te]
                    ratio = _span_f1_score(sub_q, trimmed_toks)
                    if ratio < 0.78:
                        continue
                    span_words = _span_words_for_token_slice(flat_words, token_stream, ts, te)
                    if not _words_vertically_contiguous(span_words):
                        continue
                    hit = _make_hit(
                        span_words,
                        mon_left,
                        mon_top,
                        tier=2,
                        score=min(0.92, ratio * 0.90 + prefix_bonus),
                    )
                    if hit is not None:
                        hits.append(hit)
            if hits:
                return _dedupe_hits(hits)

    # Tier 3: Option-letter ("A.", "B)", "Option B") + remaining token overlap fallback
    opt_match = _OPTION_PREFIX_RE.match(query)
    if opt_match:
        letter = opt_match.group(1).lower()
        rest_tokens = _norm_text(opt_match.group(2) or "").split()
        by_line: dict[int, list[dict[str, Any]]] = {}
        for w in flat_words:
            by_line.setdefault(int(w["line_idx"]), []).append(w)

        for w_idx, w in enumerate(flat_words):
            w_norm = _norm_text(str(w["text"]))
            if w_norm != letter:
                continue
            line_words = by_line.get(int(w["line_idx"]), [w])
            # Consider that option line plus next wrapped line if adjacent
            next_line_words = by_line.get(int(w["line_idx"]) + 1, [])
            combined_words = list(line_words)
            if next_line_words and _words_vertically_contiguous([line_words[-1], next_line_words[0]]):
                combined_words.extend(next_line_words)
            combined_toks = [t for cw in combined_words for t in _norm_text(str(cw["text"])).split()]
            if rest_tokens:
                overlap = _fuzzy_token_overlap(rest_tokens, combined_toks)
                if overlap < 0.40:
                    continue
                score = 0.75 + 0.15 * overlap
            else:
                # Only accept bare option letter when word begins cleanly on line or has badge punctuation
                raw_tok = str(w["text"]).strip()
                if line_words and w is not line_words[0] and not any(ch in raw_tok for ch in (".", ")", ":")):
                    continue
                score = 0.78
            hit = _make_hit(line_words, mon_left, mon_top, tier=3, score=score)
            if hit is not None:
                hits.append(hit)

    return _dedupe_hits(hits)


def find_text_on_screen(
    query: str = "",
    *,
    monitor: int = 1,
    capture_png_fn: Callable[[int], tuple[Path, tuple[int, int, int, int]]] | None = None,
    ocr_runner_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
    own_rects_fn: Callable[[], list[tuple[int, int, int, int]]] | None = None,
) -> list[dict[str, Any]]:
    """Detect on-screen text via WinRT OCR (auto dark-mode invert+2x upscale, cross-line matching)."""
    tmp_path: Path | None = None
    enh_path: Path | None = None
    should_unlink = capture_png_fn is None
    ocr_fn = ocr_runner_fn or _run_winrt_ocr_script
    own_rects = (own_rects_fn or _get_own_window_rects)()
    cleaned_query = " ".join((query or "").strip().split())

    try:
        cap_fn = capture_png_fn or _capture_fullres_monitor_png
        tmp_path, bounds = cap_fn(monitor)
        mon_left, mon_top = int(bounds[0]), int(bounds[1])

        mean_luma, enh_path, enh_scale = _inspect_luma_and_build_dark_png(tmp_path)
        is_dark = mean_luma < _DARK_LUMA_THRESHOLD and enh_path is not None

        def _evaluate_lines(raw_lines: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            lines, flat = _extract_visible_lines_and_words(raw_lines, mon_left, mon_top, own_rects)
            if not cleaned_query:
                all_boxes = [
                    {
                        "text": ln["text"],
                        "x": ln["x"],
                        "y": ln["y"],
                        "w": ln["w"],
                        "h": ln["h"],
                        "cx": ln["cx"],
                        "cy": ln["cy"],
                    }
                    for ln in lines
                ]
                return all_boxes, lines
            found = _match_query_across_words(cleaned_query, flat, mon_left, mon_top)
            formatted = [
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
                for m in found
            ]
            return formatted, lines

        if is_dark and enh_path is not None:
            enh_lines = _rescale_ocr_lines(ocr_fn(enh_path), enh_scale)
            results, vis_lines = _evaluate_lines(enh_lines)
            if results or not cleaned_query:
                if not cleaned_query and not vis_lines:
                    raw_res, _ = _evaluate_lines(ocr_fn(tmp_path))
                    return raw_res
                return results
            # Fallback to raw pass in case bright modal inside dark desktop contains the target
            raw_res, _ = _evaluate_lines(ocr_fn(tmp_path))
            return raw_res

        raw_lines = ocr_fn(tmp_path)
        results, vis_lines = _evaluate_lines(raw_lines)
        if results and cleaned_query:
            return results
        if enh_path is not None and (not vis_lines or cleaned_query):
            enh_lines = _rescale_ocr_lines(ocr_fn(enh_path), enh_scale)
            enh_res, enh_vis = _evaluate_lines(enh_lines)
            if not cleaned_query:
                return enh_res if len(enh_vis) > len(vis_lines) else results
            if enh_res:
                return enh_res
        return results
    finally:
        if enh_path is not None:
            try:
                enh_path.unlink(missing_ok=True)
            except OSError:
                pass
        if should_unlink and tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def click_screen_text(
    text: str,
    occurrence: int = 1,
    button: str = "left",
    *,
    find_text_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    find_ui_fn: Callable[[str, str], list[dict[str, Any]]] | None = None,
    click_fn: Callable[..., str] | None = None,
) -> str:
    """Locate visible text via WinRT OCR (with UIA Name fallback) and click its center cleanly."""
    query = " ".join((text or "").strip().split())
    if not query:
        return "Error: Text to click cannot be empty."

    finder = find_text_fn or (lambda q: find_text_on_screen(q))
    clicker = click_fn or mouse_action
    try:
        matches = finder(query)
    except Exception as exc:
        return f"Error: Screen OCR capture failed: {exc}"

    if not matches:
        # Automatic UIAutomation Name fallback before giving up
        ui_finder = find_ui_fn or (find_ui_control if find_text_fn is None else None)
        if ui_finder is not None:
            try:
                ui_hits = ui_finder(query, "")
            except Exception:
                ui_hits = []
            if ui_hits:
                occ = max(1, int(occurrence))
                uhit = ui_hits[occ - 1] if occ <= len(ui_hits) else ui_hits[0]
                click_msg = clicker(
                    action="click",
                    x=int(uhit["cx"]),
                    y=int(uhit["cy"]),
                    button=button,
                    coord_space="pixel",
                )
                win_label = uhit.get("window_title") or "target window"
                return (
                    f"Matched UI fallback control '{uhit['name']}' "
                    f"({uhit.get('control_type', 'Control')}) on '{win_label}' -> {click_msg}"
                )

        sample_items: list[dict[str, Any]] = []
        try:
            all_lines = finder("")
            seen_texts: set[str] = set()
            distinct_lines: list[dict[str, Any]] = []
            for item in all_lines:
                txt = str(item.get("text") or "").strip()
                if not txt or txt in seen_texts:
                    continue
                seen_texts.add(txt)
                distinct_lines.append(item)
            distinct_lines.sort(
                key=lambda item: (-_token_overlap_ratio(query, str(item.get("text") or "")), int(item.get("cy", 0)))
            )
            sample_items = distinct_lines[:10]
        except Exception:
            sample_items = []

        if sample_items:
            formatted_samples: list[str] = []
            for item in sample_items:
                txt = str(item.get("text") or "").strip()
                if "cx" in item and "cy" in item:
                    formatted_samples.append(f"{txt!r} @ ({int(item['cx'])}, {int(item['cy'])})")
                else:
                    formatted_samples.append(repr(txt))
            return (
                f"Error: Text '{query}' was not found on screen or UI controls. "
                f"Visible OCR lines (pass a short 2-5 word phrase): {'; '.join(formatted_samples)}."
            )
        return f"Error: Text '{query}' was not found on screen."

    occ = max(1, int(occurrence))
    if occ > len(matches):
        return (
            f"Error: Requested occurrence #{occ} of '{query}', "
            f"but only {len(matches)} match(es) were detected."
        )

    hit = matches[occ - 1]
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


_SCREEN_TARGETS_LOCK = threading.Lock()
_LAST_SCREEN_TARGETS: list[dict[str, Any]] = []
_INTERACTIVE_UIA_TYPES = frozenset(
    {
        "Button",
        "Edit",
        "ComboBox",
        "Hyperlink",
        "MenuItem",
        "TabItem",
        "CheckBox",
        "RadioButton",
        "ListItem",
    }
)
_ACTION_BUTTON_WORDS_RE = re.compile(
    r"^(?:next|submit|back|continue|check|confirm|save|finish|previous|skip|ok|apply)$",
    re.IGNORECASE,
)
_MCQ_LINE_START_RE = re.compile(
    r"^\s*(?:[A-Da-d]\s*[.):\-]\s+|[A-D]\s+\S|Option\s+[A-Da-d]\b)",
)


def _get_monitor_vertical_bounds(monitor: int = 1) -> tuple[int, int]:
    """Return `(mon_top, mon_height)` in physical pixels (falls back cleanly to `0, 1080`)."""
    try:
        with _create_mss() as sct:
            mons = getattr(sct, "monitors", None) or []
            idx = monitor if 0 <= monitor < len(mons) else (1 if len(mons) > 1 else 0)
            mon = mons[idx]
            return int(mon.get("top", 0)), max(1, int(mon.get("height", 1080)))
    except Exception:
        return 0, 1080


def _merge_wrapped_ocr_lines(ocr_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group multi-line wrapped MCQ options (`A./B./C./D.`) cleanly into single clickable targets."""
    sorted_items = sorted(
        [dict(item) for item in ocr_items if isinstance(item, dict) and str(item.get("text") or "").strip()],
        key=lambda m: (int(m.get("y", 0)), int(m.get("x", 0))),
    )
    merged: list[dict[str, Any]] = []
    for item in sorted_items:
        txt = " ".join(str(item.get("text") or "").split())
        x = int(item.get("x", 0))
        y = int(item.get("y", 0))
        w = max(1, int(item.get("w", 24)))
        h = max(1, int(item.get("h", 16)))
        cx = int(item.get("cx") or (x + w // 2))
        cy = int(item.get("cy") or (y + h // 2))

        if merged:
            prev = merged[-1]
            prev_txt = str(prev["text"])
            dy = y - int(prev["_last_y"])
            dx = abs(x - int(prev["x"]))
            is_new_option = bool(_MCQ_LINE_START_RE.match(txt))
            is_action_btn = bool(_ACTION_BUTTON_WORDS_RE.match(txt))
            prev_is_option = bool(_MCQ_LINE_START_RE.match(prev_txt))
            max_gap = max(30, int(int(prev["_last_h"]) * 2.0))
            if (
                prev_is_option
                and not is_new_option
                and not is_action_btn
                and 0 <= dy <= max_gap
                and dx <= 80
            ):
                prev["text"] = f"{prev_txt} {txt}".strip()
                prev["_last_y"] = y
                prev["_last_h"] = h
                continue

        merged.append(
            {
                "text": txt,
                "x": x,
                "y": y,
                "w": w,
                "h": h,
                "cx": cx,
                "cy": cy,
                "_last_y": y,
                "_last_h": h,
            }
        )
    return merged


def get_last_screen_targets() -> list[dict[str, Any]]:
    """Return a thread-safe snapshot of pre-scanned numbered screen targets."""
    with _SCREEN_TARGETS_LOCK:
        return [dict(item) for item in _LAST_SCREEN_TARGETS]


def scan_screen_targets(
    max_targets: int = 55,
    *,
    monitor: int = 1,
    include_chrome: bool = False,
    mon_bounds: tuple[int, int] | None = None,
    ocr_list_fn: Callable[[], list[dict[str, Any]]] | None = None,
    uia_list_fn: Callable[[], list[dict[str, Any]]] | None = None,
    own_rects_fn: Callable[[], list[tuple[int, int, int, int]]] | None = None,
) -> list[dict[str, Any]]:
    """Scan content-first OCR lines + interactive UIA controls into deduplicated targets `[1..N]`."""
    own_rects = (own_rects_fn or _get_own_window_rects)()
    mon_top, mon_h = mon_bounds if mon_bounds is not None else _get_monitor_vertical_bounds(monitor)
    top_cutoff = mon_top + int(mon_h * 0.14)
    bottom_cutoff = mon_top + int(mon_h * 0.94)

    def _in_chrome_or_taskbar(cy_val: int) -> bool:
        if include_chrome:
            return False
        return cy_val < top_cutoff or cy_val > bottom_cutoff

    try:
        ocr_items = list((ocr_list_fn or (lambda: find_text_on_screen("", monitor=monitor)))())
    except Exception:
        ocr_items = []

    try:
        if uia_list_fn is not None:
            raw_uia = list(uia_list_fn())
        else:
            pref_hwnd, _ = get_last_external_window()
            raw_uia = _run_uia_control_script("", "", preferred_hwnd=pref_hwnd)
    except Exception:
        raw_uia = []

    # Filter OCR first, then merge wrapped MCQ option lines before UIA so content options win IDs
    filtered_ocr: list[dict[str, Any]] = []
    for item in ocr_items:
        if not isinstance(item, dict):
            continue
        cx = int(item.get("cx") or (int(item.get("x", 0)) + max(1, int(item.get("w", 1))) // 2))
        cy = int(item.get("cy") or (int(item.get("y", 0)) + max(1, int(item.get("h", 1))) // 2))
        if _point_in_rects(cx, cy, own_rects) or _in_chrome_or_taskbar(cy):
            continue
        filtered_ocr.append(item)

    merged_ocr = _merge_wrapped_ocr_lines(filtered_ocr)
    candidates: list[dict[str, Any]] = []

    for item in merged_ocr:
        label = str(item["text"]).strip()
        if not label:
            continue
        is_opt = bool(_MCQ_LINE_START_RE.match(label))
        is_act = bool(_ACTION_BUTTON_WORDS_RE.match(label))
        priority = 0 if (is_opt or is_act) else 2
        candidates.append(
            {
                "label": label[:80],
                "kind": "option" if is_opt else ("button" if is_act else "text"),
                "source": "ocr",
                "x": int(item["x"]),
                "y": int(item["y"]),
                "w": int(item["w"]),
                "h": int(item["h"]),
                "cx": int(item["cx"]),
                "cy": int(item["cy"]),
                "_prio": priority,
            }
        )

    for item in raw_uia:
        if not isinstance(item, dict):
            continue
        ctype_raw = str(item.get("control_type") or "").replace("ControlType.", "").strip()
        if ctype_raw and ctype_raw not in _INTERACTIVE_UIA_TYPES:
            continue
        label = " ".join(str(item.get("name") or item.get("automation_id") or "").split())
        if not label:
            continue
        cx = int(item.get("cx") or (int(item.get("x", 0)) + max(1, int(item.get("w", 1))) // 2))
        cy = int(item.get("cy") or (int(item.get("y", 0)) + max(1, int(item.get("h", 1))) // 2))
        if _point_in_rects(cx, cy, own_rects) or _in_chrome_or_taskbar(cy):
            continue
        role = "input" if ctype_raw in ("Edit", "ComboBox") else "button"
        candidates.append(
            {
                "label": label[:80],
                "kind": role,
                "source": "uia",
                "x": int(item.get("x", cx)),
                "y": int(item.get("y", cy)),
                "w": int(item.get("w", 24)),
                "h": int(item.get("h", 20)),
                "cx": cx,
                "cy": cy,
                "_prio": 1 if role == "input" else 3,
            }
        )

    # Deduplicate prioritizing content OCR options & buttons ahead of UIA containers
    candidates.sort(key=lambda t: (int(t["_prio"]), int(t["cy"]), int(t["cx"])))
    deduped: list[dict[str, Any]] = []
    for cand in candidates:
        cx, cy = int(cand["cx"]), int(cand["cy"])
        if any(math.hypot(cx - int(k["cx"]), cy - int(k["cy"])) <= 28.0 for k in deduped):
            continue
        clean_cand = {k: v for k, v in cand.items() if k != "_prio"}
        deduped.append(clean_cand)

    limit = max(1, int(max_targets))
    selected = deduped[:limit]
    selected.sort(key=lambda t: (int(t["cy"]), int(t["cx"])))
    numbered: list[dict[str, Any]] = []
    for idx, item in enumerate(selected, start=1):
        numbered.append({"id": idx, **item})

    with _SCREEN_TARGETS_LOCK:
        _LAST_SCREEN_TARGETS[:] = numbered
    return [dict(item) for item in numbered]


def format_screen_targets_note(targets: list[dict[str, Any]], *, max_chars: int = 2200) -> str:
    """Format compact `[id] "label" (kind)` map so Vayu can call `click_target_id(target_id=...)`."""
    if not targets:
        return ""
    header = "Pre-scanned clickable screen targets (call click_target_id FIRST when one matches):"
    parts: list[str] = [header]
    used = len(header)
    for item in targets:
        label = str(item.get("label") or "").replace('"', "'")
        entry = f"[{int(item['id'])}] \"{label}\" ({item.get('kind', 'text')})"
        if used + len(entry) + 1 > max_chars:
            break
        parts.append(entry)
        used += len(entry) + 1
    return "\n".join(parts)


def click_target_id(
    target_id: int,
    button: str = "left",
    text_to_type: str = "",
    press_enter: bool = False,
    *,
    targets: list[dict[str, Any]] | None = None,
    click_fn: Callable[..., str] | None = None,
    clipboard_get_fn: Callable[[], str] | None = None,
    clipboard_set_fn: Callable[[str], None] | None = None,
    send_keys_fn: Callable[..., None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> str:
    """Click a pre-scanned screen target by ID and optionally type text + press Enter."""
    active_targets = targets if targets is not None else get_last_screen_targets()
    if not active_targets:
        return "Error: No pre-scanned screen targets are available. Use click_screen_text or click_ui_element instead."

    try:
        tid = int(target_id)
    except (TypeError, ValueError):
        return f"Error: Invalid target_id {target_id!r}."

    hit = next((t for t in active_targets if int(t.get("id", -1)) == tid), None)
    if hit is None:
        return (
            f"Error: Screen target_id={tid} not found "
            f"(available IDs: 1..{len(active_targets)})."
        )

    clicker = click_fn or mouse_action
    sleeper = sleep_fn or time.sleep
    sender = send_keys_fn or send_key_combo
    cx, cy = int(hit["cx"]), int(hit["cy"])
    click_msg = clicker(action="click", x=cx, y=cy, button=button, coord_space="pixel")
    parts = [f"Clicked target [{tid}] '{hit.get('label', '')}' -> {click_msg}"]

    if text_to_type:
        sleeper(0.100)
        prev_clip = safe_clipboard_get(clipboard_get_fn)
        try:
            if safe_clipboard_set(text_to_type, clipboard_set_fn):
                sleeper(0.030)
                sender(VK_CONTROL, VK_V)
                sleeper(0.040)
                parts.append(f"Typed {text_to_type!r}")
            else:
                parts.append("Warning: Clipboard unavailable when typing text")
        finally:
            safe_clipboard_set(prev_clip, clipboard_set_fn)

    if press_enter:
        sleeper(0.040)
        sender(VK_RETURN)
        parts.append("Pressed Enter")

    return ". ".join(parts)
