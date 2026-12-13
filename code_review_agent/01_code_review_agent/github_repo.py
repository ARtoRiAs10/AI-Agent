"""Real GitHub REST backend for the code-review agent's tools.

Used when ``GITHUB_REPO=owner/repo`` is set (see ``agent.make_repo_backend``);
otherwise the agent falls back to the deterministic ``mock_repo``.

- ``get_file_content``  -> GET /repos/{owner}/{repo}/contents/{path}
  (raw media type; truncated to 30k chars for the model)
- ``get_blame_summary`` -> GET /repos/{owner}/{repo}/commits?path=…
  (GitHub's blame API is GraphQL-only; recent-commit authorship is the
  pragmatic REST equivalent for judging churn/risk)
- ``search_repo``       -> GET /search/code?q=…+repo:{owner}/{repo}

The token (``GITHUB_TOKEN``, optional — unauthenticated works for public
repos at lower rate limits) is sent only in the Authorization header and
never logged. All calls have explicit timeouts; HTTP errors are returned
as short strings (tool results feed the model — a failed lookup must not
crash the review).
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

DEFAULT_API_BASE = "https://api.github.com"
MAX_CONTENT_CHARS = 30_000


class GitHubRepoBackend:
    def __init__(
        self,
        repo: str,
        token: str | None = None,
        api_base: str = DEFAULT_API_BASE,
        timeout_s: float = 20.0,
        session: Any | None = None,
    ) -> None:
        if "/" not in repo or repo.startswith("/") or repo.endswith("/"):
            raise ValueError(f"GITHUB_REPO must look like 'owner/repo', got {repo!r}")
        self.repo = repo
        self.owner, self.name = repo.split("/", 1)
        self.token = token
        self.api_base = api_base.rstrip("/")
        self.timeout_s = timeout_s
        self._session = session if session is not None else requests.Session()

    def _headers(self, accept: str) -> dict[str, str]:
        headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _get(self, path: str, accept: str, params: dict[str, Any] | None = None) -> Any:
        resp = self._session.get(
            f"{self.api_base}{path}",
            headers=self._headers(accept),
            params=params,
            timeout=self.timeout_s,
        )
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            logger.warning("github GET %s -> HTTP %s", path, resp.status_code)
            return None
        return resp

    @staticmethod
    def _quote_path(path: str) -> str:
        # Reject traversal-looking paths; quote each segment for the API URL.
        clean = path.lstrip("/")
        if ".." in clean.split("/"):
            raise ValueError(f"unsafe repo path: {path!r}")
        return "/".join(quote(seg) for seg in clean.split("/"))

    def get_file_content(self, path: str) -> str:
        try:
            quoted = self._quote_path(path)
        except ValueError as exc:
            return f"[github] {exc}"
        resp = self._get(
            f"/repos/{self.owner}/{self.name}/contents/{quoted}", "application/vnd.github.raw+json"
        )
        if resp is None:
            return f"[github] No content found for {path} (HTTP 404 or API error; see logs)"
        text = resp.text or ""
        if len(text) > MAX_CONTENT_CHARS:
            text = text[:MAX_CONTENT_CHARS] + "\n…[truncated]"
        return text

    def get_blame_summary(self, path: str) -> str:
        try:
            quoted = self._quote_path(path)
        except ValueError as exc:
            return f"[github] {exc}"
        resp = self._get(
            f"/repos/{self.owner}/{self.name}/commits",
            "application/vnd.github+json",
            params={"path": quoted, "per_page": 10},
        )
        if resp is None:
            return f"[github] No history found for {path}"
        try:
            commits = resp.json()
        except ValueError:
            return f"[github] No history found for {path}"
        authors = []
        latest_date = ""
        for c in commits[:10]:
            author = ((c.get("commit") or {}).get("author") or {}).get("name") or "unknown"
            authors.append(author)
            latest_date = latest_date or ((c.get("commit") or {}).get("author") or {}).get(
                "date", ""
            )
        if not authors:
            return f"[github] No history found for {path}"
        unique = sorted(set(authors))
        return (
            f"[github] {len(commits)} recent commit(s) for {path}; "
            f"authors: {', '.join(unique)}; latest: {latest_date}"
        )

    def search_repo(self, query: str) -> str:
        if not query.strip():
            return "[github] empty search query"
        resp = self._get(
            "/search/code",
            "application/vnd.github+json",
            params={"q": f"{query} repo:{self.repo}", "per_page": 10},
        )
        if resp is None:
            return (
                f"[github] No matches for '{query}' "
                "(search API error or unauthenticated rate limit)"
            )
        try:
            items = resp.json().get("items") or []
        except (ValueError, AttributeError):
            return f"[github] No matches for '{query}'"
        if not items:
            return f"[github] No matches for '{query}'"
        paths = ", ".join(str(i.get("path", "?")) for i in items[:10])
        return f"[github] Matches for '{query}': {paths}"
