"""local_search: zero-dependency web search for non-OpenAI (local/Ollama) backends.

On OpenAI, hosted `web_search` runs server-side (tools/web_search.py). When Q runs on a local
model (Ollama / LM Studio / OpenAI-compat), tools/__init__.py automatically swaps in this tool
instead (name: `search_web`) so local users keep web lookups.

Priority:
  1. SEARXNG_URL in .env (self-hosted private SearXNG JSON API: {url}/search?q=...&format=json)
  2. DuckDuckGo Lite HTML (zero API key, zero extra packages, httpx + stdlib html.parser)

If a search hits a block/CAPTCHA/rate-limit, I stop immediately and tell the model honestly
instead of trying to bypass anything.
"""

from __future__ import annotations

import html
import os
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlparse

import httpx

PERMISSION = "read"
ABILITY = "search the web for current information"
SILENT = True
TERMINAL = False
LOCAL_ONLY = True    # only exposed when hosted OpenAI web_search is unavailable

TIMEOUT_S = 10.0
MAX_RESULTS = 5
_BOT_MARKERS = (
    "anomaly-modal",
    "verify you are human",
    "captcha",
    "bots use duckduckgo",
    "unusual traffic",
)

SCHEMA = {
    "type": "function",
    "name": "search_web",
    "description": (
        "Search the web for current facts or something I asked you to look up. "
        "Returns top titles, URLs, and short snippets. Answer in 1-3 short spoken sentences "
        "and never read URLs out loud."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Concise search query.",
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    "strict": True,
}


def _unwrap_ddg_url(href: str) -> str:
    raw = html.unescape((href or "").strip())
    if raw.startswith("//"):
        raw = "https:" + raw
    parsed = urlparse(raw)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        uddg = qs.get("uddg")
        if uddg:
            return unquote(uddg[0])
    return raw


def _clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text or "")).strip()


class _DDGLiteParser(HTMLParser):
    """Minimal parser for lite.duckduckgo.com/lite/ result rows."""

    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict[str, str]] = []
        self._in_link = False
        self._in_snippet = False
        self._cur_href = ""
        self._cur_title: list[str] = []
        self._cur_snippet: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        amap = dict(attrs)
        cls = amap.get("class") or ""
        if tag == "a" and "result-link" in cls:
            self._in_link = True
            self._cur_href = _unwrap_ddg_url(amap.get("href") or "")
            self._cur_title = []
        elif tag == "td" and "result-snippet" in cls:
            self._in_snippet = True
            self._cur_snippet = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_link:
            self._in_link = False
            title = _clean_ws("".join(self._cur_title))
            if title and self._cur_href.startswith(("http://", "https://")):
                self.results.append({"title": title, "url": self._cur_href, "snippet": ""})
        elif tag == "td" and self._in_snippet:
            self._in_snippet = False
            snippet = _clean_ws("".join(self._cur_snippet))
            if self.results and not self.results[-1]["snippet"]:
                self.results[-1]["snippet"] = snippet[:220]

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)


def parse_ddg_lite(page_html: str, max_results: int = MAX_RESULTS) -> list[dict[str, str]]:
    parser = _DDGLiteParser()
    parser.feed(page_html or "")
    return parser.results[:max_results]


def _search_searxng(base_url: str, query: str) -> list[dict[str, str]]:
    url = base_url.rstrip("/") + "/search"
    with httpx.Client(timeout=TIMEOUT_S, follow_redirects=True) as client:
        resp = client.get(url, params={"q": query, "format": "json"})
        resp.raise_for_status()
        data = resp.json()
    out: list[dict[str, str]] = []
    for item in (data.get("results") or [])[:MAX_RESULTS]:
        title = _clean_ws(str(item.get("title", "")))
        href = str(item.get("url", "")).strip()
        snippet = _clean_ws(str(item.get("content", "")))[:220]
        if title and href.startswith(("http://", "https://")):
            out.append({"title": title, "url": href, "snippet": snippet})
    return out


def _search_ddg_lite(query: str) -> tuple[list[dict[str, str]], str | None]:
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    with httpx.Client(timeout=TIMEOUT_S, follow_redirects=True, headers=headers) as client:
        resp = client.post("https://lite.duckduckgo.com/lite/", data={"q": query})
    if resp.status_code in (202, 403, 429):
        return [], "blocked or rate-limited"
    resp.raise_for_status()
    low = resp.text.lower()
    if any(marker in low for marker in _BOT_MARKERS):
        return [], "blocked by an anti-bot check"
    return parse_ddg_lite(resp.text, MAX_RESULTS), None


def _format_results(query: str, results: list[dict[str, str]]) -> str:
    if not results:
        return f"No web results found for '{query}'."
    lines = [f"Web results for '{query}':"]
    for i, item in enumerate(results, 1):
        lines.append(f"{i}. {item['title']} — {item['url']}")
        if item["snippet"]:
            lines.append(f"   {item['snippet']}")
    return "\n".join(lines)


def run(query: str = "") -> str:
    q = (query or "").strip()
    if not q:
        return "Error: empty search query."
    searx_url = (os.getenv("SEARXNG_URL") or "").strip()
    try:
        if searx_url:
            return _format_results(q, _search_searxng(searx_url, q))
        results, err = _search_ddg_lite(q)
        if err:
            return (
                f"Search unavailable right now ({err}). "
                "I can open a browser search with new_tab_search instead."
            )
        return _format_results(q, results)
    except Exception as exc:
        return f"Search failed ({type(exc).__name__}: {exc}). I can open a browser search with new_tab_search instead."
