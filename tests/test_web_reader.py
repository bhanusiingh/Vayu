"""Unit tests for `vayu.tools.web_reader` (HTML cleaning, article extraction, DuckDuckGo snippets)."""

from __future__ import annotations

import httpx

from vayu.tools.web_reader import extract_readable_text, fetch_webpage_text, web_search_snippets


def test_extract_readable_text_prioritizes_article_and_strips_clutter() -> None:
    html = """
    <html>
      <head>
        <title>Vayu Local AI Guide</title>
        <style>.hidden { display: none; }</style>
        <script>console.log("ignore me");</script>
      </head>
      <body>
        <nav>Home | Docs | Login</nav>
        <aside>Sponsored Ad Banner</aside>
        <article>
          <h1>Fast Local Inference</h1>
          <p>Running qwen3.5:4b on RTX 4050 stays 100% in VRAM at 16K context.</p>
        </article>
        <footer>Copyright 2026</footer>
      </body>
    </html>
    """
    title, text = extract_readable_text(html)
    assert title == "Vayu Local AI Guide"
    assert "Fast Local Inference" in text
    assert "100% in VRAM" in text
    assert "ignore me" not in text
    assert "Sponsored Ad Banner" not in text
    assert "Copyright 2026" not in text


def test_fetch_webpage_text_uses_fast_httpx_without_playwright() -> None:
    sample_html = "<html><head><title>Example</title></head><body><main><p>" + ("Hello Vayu! " * 20) + "</p></main></body></html>"
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=sample_html))
    client = httpx.Client(transport=transport)

    class _NeverCalledController:
        def fetch_page_text(self, *a, **kw):
            raise AssertionError("Playwright fallback should not be called on clean HTTP 200")

    res = fetch_webpage_text("example.com", controller=_NeverCalledController(), client=client)  # type: ignore[arg-type]
    assert res["success"] is True
    assert res["source"] == "httpx"
    assert res["title"] == "Example"
    assert "Hello Vayu!" in res["content"]


def test_fetch_webpage_text_falls_back_to_playwright_on_js_wall() -> None:
    blocked_html = "<html><body>Please enable JavaScript to continue.</body></html>"
    transport = httpx.MockTransport(lambda req: httpx.Response(403, text=blocked_html))
    client = httpx.Client(transport=transport)

    class _FakeController:
        def fetch_page_text(self, url: str, max_chars: int = 8000):
            return {
                "success": True,
                "url": url,
                "title": "Rendered Title",
                "content": "Rendered JS content",
                "source": "playwright",
            }

    res = fetch_webpage_text("https://protected.example.com", controller=_FakeController(), client=client)  # type: ignore[arg-type]
    assert res["success"] is True
    assert res["source"] == "playwright"
    assert res["content"] == "Rendered JS content"


def test_web_search_snippets_parses_duckduckgo_html() -> None:
    ddg_html = """
    <html>
      <body>
        <div class="result">
          <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org%2F3%2F">Python 3 Docs</a>
          <div class="result__snippet">Official Python programming language documentation.</div>
        </div>
        <div class="result">
          <a class="result__a" href="https://ollama.com">Ollama</a>
          <div class="result__snippet">Run local language models easily.</div>
        </div>
      </body>
    </html>
    """
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=ddg_html))
    client = httpx.Client(transport=transport)

    results = web_search_snippets("python docs", max_results=5, client=client)
    assert len(results) == 2
    assert results[0] == {
        "title": "Python 3 Docs",
        "url": "https://docs.python.org/3/",
        "snippet": "Official Python programming language documentation.",
    }
    assert results[1]["url"] == "https://ollama.com"
