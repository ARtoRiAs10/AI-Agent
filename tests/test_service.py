"""HTTP service tests: auth fail-closed, rate limit, validation, health/metrics."""

import pytest
from fastapi.testclient import TestClient

from ai_agents.config import Settings
from ai_agents.service import create_app

DIFF = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n+token = 1\n"
KEY = "test-key-123"


def make_client(**overrides):
    settings = Settings(
        api_key=None,
        force_mock=True,
        api_keys=overrides.pop("api_keys", (KEY,)),
        rate_limit_per_minute=overrides.pop("rate_limit_per_minute", 1000),
        **overrides,
    )
    return TestClient(create_app(settings=settings), raise_server_exceptions=False)


def test_health_and_ready_no_auth():
    c = make_client()
    assert c.get("/healthz").json() == {"status": "ok"}
    body = c.get("/readyz").json()
    assert body["status"] == "ready" and body["mock_mode"] is True


def test_agent_endpoint_requires_key():
    c = make_client()
    assert c.post("/v1/code-review", json={"diff": DIFF}).status_code == 401
    assert (
        c.post("/v1/code-review", json={"diff": DIFF}, headers={"X-API-Key": "wrong"}).status_code
        == 401
    )
    r = c.post("/v1/code-review", json={"diff": DIFF}, headers={"X-API-Key": KEY})
    assert r.status_code == 200
    assert r.json()["meta"]["backend"] == "mock"  # no GITHUB_REPO configured
    assert r.headers.get("x-request-id")


def test_service_fail_closed_without_configured_keys():
    c = make_client(api_keys=())
    assert c.post("/v1/code-review", json={"diff": DIFF}).status_code == 503


def test_rate_limit_returns_429():
    c = make_client(rate_limit_per_minute=2)
    h = {"X-API-Key": KEY}
    codes = [
        c.post("/v1/code-review", json={"diff": DIFF}, headers=h).status_code for _ in range(3)
    ]
    assert codes == [200, 200, 429]


def test_validation_and_size_caps():
    c = make_client(max_diff_chars=50)
    h = {"X-API-Key": KEY}
    assert c.post("/v1/code-review", json={"diff": ""}, headers=h).status_code == 422
    assert c.post("/v1/code-review", json={"diff": "x" * 100}, headers=h).status_code == 413
    assert c.post("/v1/research", json={"question": "x" * 501}, headers=h).status_code == 422


def test_support_and_research_endpoints():
    c = make_client()
    h = {"X-API-Key": KEY}
    r = c.post(
        "/v1/support/resolve",
        headers=h,
        json={
            "ticket_id": "T-1",
            "customer_id": "C-500",
            "order_id": "O-9001",
            "subject": "Where?",
            "body": "package?",
        },
    )
    assert r.status_code == 200
    # mock mode never fakes a resolution -> fail-safe escalate, backend flagged mock
    assert r.json()["result"]["action"] == "escalate"
    assert r.json()["meta"]["backend"] == "mock"
    r2 = c.post("/v1/research", headers=h, json={"question": "Enter SEA?"})
    assert r2.status_code == 200 and r2.json()["meta"]["backend"] == "mock"


def test_metrics_requires_auth_when_keys_configured():
    c = make_client()
    assert c.get("/metrics").status_code == 401
    r = c.get("/metrics", headers={"X-API-Key": KEY})
    assert r.status_code == 200 and "ai_agents_requests_total" in r.text


def test_provider_error_is_generic_502():
    from ai_agents.llm_client import LLMClient

    def boom_factory():
        client = LLMClient(settings=Settings(api_key="sk-x", backoff_base_s=0.0, max_retries=0))

        def _raise(*a, **k):
            raise RuntimeError("provider secret detail sk-or-v1-should-not-leak")

        client.complete = _raise  # type: ignore[method-assign]
        return client

    settings = Settings(api_key=None, api_keys=(KEY,))
    c = TestClient(
        create_app(settings=settings, llm_factory=boom_factory), raise_server_exceptions=False
    )
    r = c.post("/v1/research", json={"question": "q?"}, headers={"X-API-Key": KEY})
    assert r.status_code == 502  # generic by design; detail stays in server logs
    assert "should-not-leak" not in r.text


@pytest.fixture(autouse=True)
def _no_500_leak():
    yield
