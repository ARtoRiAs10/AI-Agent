import pytest
import requests

from ai_agents.config import Settings
from ai_agents.llm_client import LLMClient, LLMError
from ai_agents.observability import redact
from tests.fakes import FakeResponse, FakeSession, ok_response, tool_response


def err(status):
    return FakeResponse(status, {}, f"error {status}")


def make_client(queue, **kw):
    settings = Settings(
        api_key="sk-test",
        model="m1",
        backoff_base_s=0.0,
        max_retries=kw.pop("max_retries", 3),
        fallback_model=kw.pop("fallback_model", None),
    )
    session = FakeSession(queue)
    return LLMClient(settings=settings, session=session, sleep=lambda _: None), session


def test_retry_on_503_then_success():
    client, session = make_client([err(503), ok_response("recovered")])
    assert client.complete("s", "u") == "recovered"
    assert len(session.calls) == 2
    assert client.usage["calls"] == 1 and client.usage["prompt_tokens"] == 10


def test_no_retry_on_401():
    client, session = make_client([err(401)])
    with pytest.raises(LLMError, match="401"):
        client.complete("s", "u")
    assert len(session.calls) == 1


def test_404_actionable_message():
    client, _ = make_client([err(404)])
    with pytest.raises(LLMError, match="OPENROUTER_MODEL"):
        client.complete("s", "u")


def test_404_uses_configured_fallback_model():
    client, session = make_client(
        [err(404), ok_response("from-fallback")], fallback_model="fallback-1"
    )
    assert client.complete("s", "u") == "from-fallback"
    assert session.calls[1]["json"]["model"] == "fallback-1"


def test_network_error_retried_then_success():
    client, session = make_client([requests.ConnectionError("boom"), ok_response("ok")])
    assert client.complete("s", "u") == "ok"
    assert len(session.calls) == 2


def test_retries_exhausted_raises():
    client, session = make_client([err(503), err(503), err(503)], max_retries=2)
    with pytest.raises(LLMError, match="503"):
        client.complete("s", "u")
    assert len(session.calls) == 3  # 1 initial + 2 retries


def test_tool_loop_and_transcript():
    client, _ = make_client([tool_response("lookup", {"q": "x"}), ok_response("done")])
    seen = []
    text, transcript = client.run_tool_loop(
        "s",
        "u",
        [
            {
                "name": "lookup",
                "description": "d",
                "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}},
            }
        ],
        lambda n, i: seen.append((n, i)) or "result",
    )
    assert text == "done"
    assert seen == [("lookup", {"q": "x"})]
    assert transcript[0]["result"] == "result"


def test_mock_mode_skips_terminal_tools():
    client = LLMClient(settings=Settings(api_key=None))
    assert client.mock
    calls = []
    _, transcript = client.run_tool_loop(
        "s",
        "u",
        [
            {
                "name": "search_kb",
                "description": "search",
                "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
            {
                "name": "issue_resolution",
                "description": "call exactly once",
                "input_schema": {"type": "object", "properties": {}},
            },
        ],
        lambda n, i: calls.append(n) or "ok",
    )
    assert calls == ["search_kb"]  # terminal decision is NEVER faked in mock mode
    assert [t["tool"] for t in transcript] == ["search_kb"]


def test_redact_and_repr_hide_secrets():
    assert "sk-or-v1-" not in redact("k sk-or-v1-abcdefghij Bearer abcdefgh")
    assert "sk-secret" not in repr(Settings(api_key="sk-secret"))


def test_settings_validation(monkeypatch):
    monkeypatch.setenv("AGENT_MAX_RETRIES", "99")
    with pytest.raises(ValueError, match="between 0 and 10"):
        Settings.from_env()
    monkeypatch.setenv("AGENT_MAX_RETRIES", "3")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "ftp://x")
    with pytest.raises(ValueError, match="http"):
        Settings.from_env()


def test_cli_entrypoint(capsys):
    from ai_agents.cli import main

    main()
    assert "ai-agents" in capsys.readouterr().out
