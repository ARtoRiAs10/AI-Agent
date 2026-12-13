"""Real web search + fetch backends for the research agent.

Provider selection (env ``RESEARCH_SEARCH_PROVIDER``):
- ``mock`` (default): deterministic built-in index (``mock_web``).
- ``brave``: Brave Search API (needs ``RESEARCH_SEARCH_API_KEY``/``BRAVE_API_KEY``).
- ``tavily``: Tavily Search API (needs ``RESEARCH_SEARCH_API_KEY``/``TAVILY_API_KEY``).
- ``duckduckgo``: DuckDuckGo HTML endpoint (no key; unofficial — verified to
  return a 202 bot-challenge from this environment, so prefer Brave/Tavily
  with a key for production reliability).

If a keyed provider is selected without a key, we log a warning and fall
back to mock so a misconfigured deployment degrades visibly, not silently
(the service response flags ``meta.backend``).

``fetch`` (real providers) uses an SSRF-guarded fetcher: http/https only,
DNS answers must all be public IPs, redirects are re-validated, bodies are
size-capped and HTML is stripped to text. Residual DNS-rebinding TOCTOU
exists (the HTTP client re-resolves); run fetch-enabled deployments in a
network namespace without route to internal services for full isolation.
"""

from __future__ import annotations

import html
import ipaddress
import logging
import os
import re
import socket
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

MAX_FETCH_BYTES = 512 * 1024
MAX_FETCH_CHARS = 8_000
MAX_REDIRECTS = 3


# --------------------------------------------------------------------- fetch
def _assert_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"refusing non-http(s) or host-less URL: {url[:80]!r}")
    if parsed.username or parsed.password:
        raise ValueError("refusing URL with embedded credentials")
    infos = socket.getaddrinfo(parsed.hostname, None)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise ValueError(f"refusing non-public address for {parsed.hostname}: {ip}")


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def _html_to_text(body: str) -> str:
    if "<" in body and ">" in body:
        parser = _TextExtractor()
        try:
            parser.feed(body)
            text = " ".join(parser.parts)
        except Exception:  # malformed HTML: fall through to regex strip
            text = re.sub(r"<[^>]+>", " ", body)
    else:
        text = body
    return re.sub(r"\s+", " ", html.unescape(text)).strip()[:MAX_FETCH_CHARS]


def safe_fetch(url: str, timeout_s: float = 10.0, session: Any | None = None) -> str:
    """Fetch + extract text with SSRF, redirect, size and timeout guards."""
    sess = session or requests.Session()
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        try:
            _assert_public_url(current)
        except (ValueError, socket.gaierror, UnicodeError) as exc:
            return f"[fetch] refused: {exc}"
        try:
            resp = sess.get(
                current,
                timeout=timeout_s,
                stream=True,
                allow_redirects=False,
                headers={"User-Agent": "ai-agents-research/1.0"},
            )
        except requests.RequestException as exc:
            return f"[fetch] error retrieving {current}: {type(exc).__name__}"
        if resp.status_code in {301, 302, 303, 307, 308}:
            location = resp.headers.get("Location", "")
            if not location:
                return "[fetch] redirect without Location"
            current = requests.compat.urljoin(current, location)
            continue
        if resp.status_code >= 400:
            return f"[fetch] HTTP {resp.status_code} for {current}"
        chunks, total = [], 0
        for chunk in resp.iter_content(chunk_size=8192):
            total += len(chunk)
            if total > MAX_FETCH_BYTES:
                chunks.append(chunk[: MAX_FETCH_BYTES - (total - len(chunk))])
                break
            chunks.append(chunk)
        body = b"".join(chunks).decode("utf-8", errors="ignore")
        return _html_to_text(body) or "[fetch] no readable text found"
    return "[fetch] too many redirects"


# -------------------------------------------------------------------- search
class _DuckDuckGoParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._field: str | None = None

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        attr = dict(attrs)
        classes = attr.get("class", "")
        if tag == "a" and "result__a" in classes:
            self._current = {"title": "", "url": attr.get("href", ""), "snippet": ""}
            self._field = "title"
        elif tag == "a" and "result__snippet" in classes and self._current is not None:
            self._field = "snippet"

    def handle_data(self, data: str) -> None:
        if self._current is not None and self._field:
            self._current[self._field] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._field == "title" and self._current is not None:
            self.results.append(self._current)
            self._current = None
            self._field = None
        elif tag == "a" and self._field == "snippet":
            self._field = None


class RealSearchBackend:
    """Brave / Tavily / DuckDuckGo search + SSRF-safe fetch."""

    def __init__(
        self,
        provider: str,
        api_key: str | None = None,
        timeout_s: float = 15.0,
        session: Any | None = None,
    ) -> None:
        self.provider = provider
        self.backend_name = provider
        self.api_key = api_key
        self.timeout_s = timeout_s
        self._session = session if session is not None else requests.Session()

    # -- brave
    def _search_brave(self, query: str) -> list[dict[str, str]]:
        resp = self._session.get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"X-Subscription-Token": self.api_key or "", "Accept": "application/json"},
            params={"q": query, "count": 5},
            timeout=self.timeout_s,
        )
        if resp.status_code >= 400:
            logger.warning("brave search HTTP %s", resp.status_code)
            return []
        results = ((resp.json().get("web") or {}).get("results")) or []
        return [
            {
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "snippet": r.get("description", ""),
            }
            for r in results
        ]

    # -- tavily
    def _search_tavily(self, query: str) -> list[dict[str, str]]:
        resp = self._session.post(
            "https://api.tavily.com/search",
            json={"api_key": self.api_key, "query": query, "max_results": 5},
            timeout=self.timeout_s,
        )
        if resp.status_code >= 400:
            logger.warning("tavily search HTTP %s", resp.status_code)
            return []
        return [
            {"title": r.get("title", ""), "url": r.get("url", ""), "snippet": r.get("content", "")}
            for r in (resp.json().get("results") or [])
        ]

    # -- duckduckgo html
    def _search_duckduckgo(self, query: str) -> list[dict[str, str]]:
        resp = self._session.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            timeout=self.timeout_s,
            headers={"User-Agent": "ai-agents-research/1.0"},
        )
        if resp.status_code != 200:
            # 202 is DDG's bot challenge (seen from datacenter IPs); >=400 are errors.
            logger.warning("duckduckgo search HTTP %s (empty/challenge page)", resp.status_code)
            return []
        parser = _DuckDuckGoParser()
        parser.feed(resp.text or "")
        out = []
        for r in parser.results[:5]:
            url = r["url"]
            if "uddg=" in url:  # DDG redirect wrapper
                from urllib.parse import parse_qs, unquote

                qs = parse_qs(urlparse(url).query)
                if qs.get("uddg"):
                    url = unquote(qs["uddg"][0])
            out.append({"title": r["title"].strip(), "url": url, "snippet": r["snippet"].strip()})
        return out

    def search_web(self, query: str) -> list[dict[str, str]]:
        try:
            if self.provider == "brave":
                return self._search_brave(query)
            if self.provider == "tavily":
                return self._search_tavily(query)
            return self._search_duckduckgo(query)
        except (requests.RequestException, ValueError) as exc:
            logger.warning("search (%s) failed: %s", self.provider, type(exc).__name__)
            return []

    def fetch(self, url: str) -> str:
        return safe_fetch(url, timeout_s=min(self.timeout_s, 10.0), session=self._session)


class MockSearchBackend:
    """Deterministic offline backend (the original mock_web)."""

    backend_name = "mock"

    def search_web(self, query: str) -> list[dict[str, str]]:
        import mock_web

        return mock_web.search_web(query)

    def fetch(self, url: str) -> str:
        import mock_web

        return mock_web.fetch(url)


def _api_key(provider: str) -> str | None:
    generic = os.environ.get("RESEARCH_SEARCH_API_KEY")
    specific = os.environ.get("BRAVE_API_KEY" if provider == "brave" else "TAVILY_API_KEY")
    return (specific or generic or "").strip() or None


def get_backend(provider: str | None = None, session: Any | None = None) -> Any:
    """Factory honoring RESEARCH_SEARCH_PROVIDER (default mock)."""
    provider = (provider or os.environ.get("RESEARCH_SEARCH_PROVIDER") or "mock").strip().lower()
    if provider == "mock":
        return MockSearchBackend()
    if provider in {"brave", "tavily"} and not _api_key(provider):
        logger.warning(
            "RESEARCH_SEARCH_PROVIDER=%s but no API key set; falling back to mock search", provider
        )
        return MockSearchBackend()
    if provider not in {"brave", "tavily", "duckduckgo"}:
        logger.warning("unknown RESEARCH_SEARCH_PROVIDER=%r; falling back to mock search", provider)
        return MockSearchBackend()
    return RealSearchBackend(provider, api_key=_api_key(provider), session=session)
