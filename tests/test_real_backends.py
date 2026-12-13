"""Real GitHub + web-search backends: fake transports, offline & deterministic."""

import socket

import github_repo
import pytest
import search_backend

from tests.fakes import FakeResponse

# ------------------------------------------------------------------- github


class FakeResp:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def json(self):
        return self._json


class RecordingSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "params": params})
        return self.response


def test_github_content_and_auth_header_not_logged():
    sess = RecordingSession(FakeResp(200, text="print('hi')"))
    be = github_repo.GitHubRepoBackend("octo/hello", token="t-secret", session=sess)
    assert be.get_file_content("app/main.py") == "print('hi')"
    call = sess.calls[0]
    assert "/repos/octo/hello/contents/app/main.py" in call["url"]
    assert call["headers"]["Authorization"] == "Bearer t-secret"
    assert "t-secret" not in call["url"]


def test_github_404_and_traversal():
    be = github_repo.GitHubRepoBackend("octo/hello", session=RecordingSession(FakeResp(404)))
    assert "No content found" in be.get_file_content("nope.py")
    assert "unsafe repo path" in be.get_file_content("../secret.py")


def test_github_blame_summary_and_search():
    commits = {
        "json": [
            {"commit": {"author": {"name": "Ada", "date": "2026-01-01"}}},
            {"commit": {"author": {"name": "Ada", "date": "2026-01-01"}}},
        ]
    }
    be = github_repo.GitHubRepoBackend(
        "octo/hello", session=RecordingSession(FakeResp(200, commits["json"]))
    )
    out = be.get_blame_summary("x.py")
    assert "Ada" in out and "1 recent" not in out  # header counts commits returned
    be2 = github_repo.GitHubRepoBackend(
        "octo/hello", session=RecordingSession(FakeResp(200, {"items": [{"path": "a.py"}]}))
    )
    assert "a.py" in be2.search_repo("foo")


def test_github_bad_repo_format():
    with pytest.raises(ValueError, match="owner/repo"):
        github_repo.GitHubRepoBackend("nope")


def test_make_repo_backend_selects_github(monkeypatch):
    from tests.loader import load_agent

    agent = load_agent("review_agent_gh", "code_review_agent/01_code_review_agent")
    from ai_agents.config import Settings

    gh = Settings(api_key=None, github_repo="octo/hello", github_token="t")
    assert isinstance(agent.make_repo_backend(gh), agent.GitHubRepoBackend)
    mock = Settings(api_key=None)
    assert agent.make_repo_backend(mock) is agent.mock_repo


# --------------------------------------------------------------------- search


class SearchSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, headers=None, params=None, timeout=None, stream=False, allow_redirects=True):
        self.calls.append({"url": url, "params": params, "headers": headers})
        if hasattr(self.response, "iter_content"):
            return self.response
        return self.response

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json})
        return self.response


def test_brave_search_parsing():
    payload = {"web": {"results": [{"title": "T", "url": "https://x.dev/a", "description": "D"}]}}
    sess = SearchSession(FakeResponse(200, payload))
    be = search_backend.RealSearchBackend("brave", api_key="k", session=sess)
    assert be.search_web("q") == [{"title": "T", "url": "https://x.dev/a", "snippet": "D"}]
    assert sess.calls[0]["headers"]["X-Subscription-Token"] == "k"


def test_tavily_search_parsing():
    payload = {"results": [{"title": "T", "url": "https://x.dev", "content": "C"}]}
    sess = SearchSession(FakeResponse(200, payload))
    be = search_backend.RealSearchBackend("tavily", api_key="k", session=sess)
    assert be.search_web("q")[0]["snippet"] == "C"


def test_duckduckgo_html_parsing_and_unwrap():
    html_text = (
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fx.dev%2Fa">'
        'Title</a><a class="result__snippet">Snip</a>'
    )
    sess = SearchSession(FakeResponse(200, {}, text=html_text))
    be = search_backend.RealSearchBackend("duckduckgo", session=sess)
    results = be.search_web("q")
    assert results[0]["title"] == "Title"
    assert results[0]["url"] == "https://x.dev/a"


def test_keyed_provider_without_key_falls_back_to_mock(monkeypatch):
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    monkeypatch.delenv("RESEARCH_SEARCH_API_KEY", raising=False)
    backend = search_backend.get_backend(provider="brave")
    assert isinstance(backend, search_backend.MockSearchBackend)


def test_safe_fetch_blocks_private_and_credentials(monkeypatch):
    def fake_resolve_private(host, port, *a, **k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_resolve_private)
    assert "refused" in search_backend.safe_fetch("https://internal.example/x")
    assert "credentials" in search_backend.safe_fetch("https://u:p@x.dev/")
    assert "non-http" in search_backend.safe_fetch("file:///etc/passwd")


def test_safe_fetch_strips_html(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda h, p, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    class Resp:
        status_code = 200
        headers = {}

        def iter_content(self, chunk_size=8192):
            yield b"<html><script>evil()</script><body><p>Hello <b>world</b></p></body></html>"

    assert (
        search_backend.safe_fetch("https://x.dev/page", session=SearchSession(Resp()))
        == "Hello world"
    )
