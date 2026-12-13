"""Public HTTP service exposing the three agents.

Production posture (fail-closed):
- Agent endpoints require a valid ``X-API-Key`` whenever the service is
  reachable; with no ``SERVICE_API_KEYS`` configured they return 503 rather
  than running unauthenticated.
- Per-client-IP fixed-window rate limiting (in-process; for multi-replica
  deployments put the service behind a gateway/Redis limiter — see README).
- Strict request validation (size + length caps), request-id correlation,
  structured access logs without bodies/secrets, generic error responses
  (details logged server-side only), optional Sentry via ``SENTRY_DSN``.
- ``/healthz`` (liveness) and ``/readyz`` (readiness: config + agents
  loadable) require no auth; ``/metrics`` requires auth when keys are set.

Run:  ``uvicorn ai_agents.service:app --host 0.0.0.0 --port 8000``
      (requires the ``service`` extra: ``pip install -e ".[service]"``)

Backend honesty: code-review operates on the submitted diff and uses the
real GitHub API when ``GITHUB_REPO`` is configured (else the mock repo);
support uses ``SUPPORT_DATA_DIR`` JSON if configured, else built-in example
data; research uses Brave/Tavily/DuckDuckGo when
``RESEARCH_SEARCH_PROVIDER`` selects one (else the mock index). Responses
carry ``meta.backend`` so operators/clients can tell mock-backed answers
from data-backed ones.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import secrets
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from ai_agents.config import Settings
from ai_agents.llm_client import LLMClient, LLMError
from ai_agents.observability import redact

logger = logging.getLogger(__name__)

_REPOS_AGENTS = {
    "code_review": "code_review_agent/01_code_review_agent",
    "support": "support_ticket_agent/02_support_ticket_agent",
    "research": "research_agent/03_research_agent",
}


def _repo_root() -> Path:
    """Locate the folder containing the three agent sub-projects.

    Works from a source checkout (src/ai_agents/service.py -> repo root),
    from the Docker image (/app, also the WORKDIR), and via the
    AI_AGENTS_HOME override for unusual deployments."""
    here = Path(__file__).resolve()
    candidates = [
        *([Path(os.environ["AI_AGENTS_HOME"])] if os.environ.get("AI_AGENTS_HOME") else []),
        Path.cwd(),
        here.parents[2],
        here.parents[3] if len(here.parents) > 3 else here.parents[2],
        Path("/app"),
    ]
    for cand in candidates:
        if (cand / "code_review_agent" / "01_code_review_agent" / "agent.py").exists():
            return cand
    raise RuntimeError(
        "cannot locate agent folders; set AI_AGENTS_HOME to the directory "
        "containing code_review_agent/ (see README deployment)"
    )


def _load_agent(unique_name: str, folder: str) -> ModuleType:
    folder_path = _repo_root() / folder
    if str(folder_path) not in sys.path:
        sys.path.insert(0, str(folder_path))
    spec = importlib.util.spec_from_file_location(unique_name, folder_path / "agent.py")
    if spec is None or spec.loader is None:  # pragma: no cover - deployment error
        raise RuntimeError(f"cannot load agent module from {folder_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CodeReviewRequest(BaseModel):
    diff: str = Field(min_length=1, description="Unified diff text of the PR")

    model_config = {"str_max_length": 50_000_000}


class TicketIn(BaseModel):
    ticket_id: str = Field(min_length=1, max_length=64)
    customer_id: str = Field(min_length=1, max_length=64)
    order_id: str = Field(min_length=1, max_length=64)
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=10_000)


class ResearchRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    max_replan_cycles: int = Field(default=2, ge=0, le=3)


class RateLimiter:
    """Fixed-window per-key limiter (in-process; see module docstring)."""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self._lock = threading.Lock()
        self._buckets: dict[str, list[float]] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            stamps = [t for t in self._buckets.get(key, []) if now - t < 60.0]
            if len(stamps) >= self.per_minute:
                self._buckets[key] = stamps
                return False
            stamps.append(now)
            self._buckets[key] = stamps
            return True


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests_total: dict[str, int] = {}
        self.errors_total: dict[str, int] = {}

    def inc(self, counter: dict[str, int], name: str) -> None:
        with self._lock:
            counter[name] = counter.get(name, 0) + 1

    def render(self) -> str:
        lines = ["# TYPE ai_agents_requests_total counter"]
        with self._lock:
            for name, value in sorted(self.requests_total.items()):
                lines.append(f'ai_agents_requests_total{{endpoint="{name}"}} {value}')
            lines.append("# TYPE ai_agents_errors_total counter")
            for name, value in sorted(self.errors_total.items()):
                lines.append(f'ai_agents_errors_total{{endpoint="{name}"}} {value}')
        return "\n".join(lines) + "\n"


def create_app(
    settings: Settings | None = None,
    llm_factory: Callable[[], LLMClient] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    make_llm: Callable[[], LLMClient] = llm_factory or (lambda: LLMClient(settings=settings))

    if settings.sentry_dsn:  # pragma: no cover - needs DSN + optional extra
        try:
            import sentry_sdk

            sentry_sdk.init(dsn=settings.sentry_dsn, traces_sample_rate=0.1)
            logger.info("sentry initialised")
        except ImportError:
            logger.warning(
                "SENTRY_DSN set but sentry-sdk not installed "
                "(pip install -e '.[observability]'); continuing without it"
            )

    app = FastAPI(title="AI Agents Service", version="1.0.0", docs_url=None, redoc_url=None)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_methods=["GET", "POST"],
            allow_headers=["X-API-Key", "Content-Type", "X-Request-Id"],
        )
    limiter = RateLimiter(settings.rate_limit_per_minute)
    metrics = Metrics()
    agents: dict[str, ModuleType] = {}

    def get_agent(name: str) -> ModuleType:
        if name not in agents:
            agents[name] = _load_agent(f"svc_{name}_agent", _REPOS_AGENTS[name])
        return agents[name]

    def require_auth(request: Request, x_api_key: str | None) -> None:
        if not settings.api_keys:
            raise HTTPException(status_code=503, detail="service authentication is not configured")
        if not x_api_key or not any(
            secrets.compare_digest(x_api_key, key) for key in settings.api_keys
        ):
            raise HTTPException(status_code=401, detail="invalid or missing API key")
        client_ip = request.client.host if request.client else "unknown"
        if not limiter.allow(client_ip):
            raise HTTPException(
                status_code=429,
                detail="rate limit exceeded; retry after 60s",
                headers={"Retry-After": "60"},
            )

    def meta(request_id: str, backend: str, llm: LLMClient) -> dict[str, Any]:
        return {
            "request_id": request_id,
            "model": llm.model,
            "mock_mode": llm.mock,
            "backend": backend,
            "llm_usage": dict(llm.usage),
        }

    def run_guarded(endpoint: str, fn: Callable[[], Any]) -> Any:
        try:
            result = fn()
        except LLMError as exc:
            metrics.inc(metrics.errors_total, endpoint)
            logger.warning("%s provider error: %s", endpoint, redact(str(exc)[:300]))
            raise HTTPException(status_code=502, detail="upstream model provider error") from exc
        except Exception as exc:  # never leak internals/tracebacks to clients
            metrics.inc(metrics.errors_total, endpoint)
            logger.error("%s failed: %s", endpoint, redact(str(exc)[:300]), exc_info=True)
            raise HTTPException(status_code=502, detail="agent execution failed") from exc
        metrics.inc(metrics.requests_total, endpoint)
        return result

    @app.middleware("http")
    async def request_id_and_log(request: Request, call_next: Any) -> Any:
        request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        start = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        logger.info(
            "%s %s -> %s (%.1fms) req=%s",
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - start) * 1000,
            request_id,
        )
        return response

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        try:
            for name in _REPOS_AGENTS:
                get_agent(name)
        except Exception as exc:  # readiness must not leak internals
            logger.error("readiness check failed: %s", redact(str(exc)[:200]))
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        llm = make_llm()
        return JSONResponse(
            content={
                "status": "ready",
                "mock_mode": llm.mock,
                "model": llm.model,
                "auth_configured": bool(settings.api_keys),
            }
        )

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics_endpoint(x_api_key: str | None = Header(default=None)) -> str:
        if settings.api_keys and not (
            x_api_key and any(secrets.compare_digest(x_api_key, k) for k in settings.api_keys)
        ):
            raise HTTPException(status_code=401, detail="invalid or missing API key")
        metrics.inc(metrics.requests_total, "metrics")
        return metrics.render()

    @app.post("/v1/code-review")
    def code_review(
        payload: CodeReviewRequest, request: Request, x_api_key: str | None = Header(default=None)
    ) -> dict[str, Any]:
        require_auth(request, x_api_key)
        if len(payload.diff) > settings.max_diff_chars:
            raise HTTPException(status_code=413, detail="diff exceeds SERVICE_MAX_DIFF_CHARS")
        llm = make_llm()
        report = run_guarded(
            "code_review", lambda: get_agent("code_review").review_pr(payload.diff, llm=llm)
        )
        backend_label = report.get("repo_backend", "diff") if isinstance(report, dict) else "diff"
        return {
            "result": report,
            "meta": meta(request.headers.get("x-request-id", ""), backend_label, llm),
        }

    @app.post("/v1/support/resolve")
    def support_resolve(
        payload: TicketIn, request: Request, x_api_key: str | None = Header(default=None)
    ) -> dict[str, Any]:
        require_auth(request, x_api_key)
        agent = get_agent("support")
        llm = make_llm()
        ticket = agent.Ticket(**payload.model_dump())
        result, transcript = run_guarded("support", lambda: agent.resolve_ticket(ticket, llm))
        backend = "file" if settings.support_data_dir else "mock"
        return {
            "result": result,
            "tool_calls": [t["tool"] for t in transcript],
            "meta": meta(request.headers.get("x-request-id", ""), backend, llm),
        }

    @app.post("/v1/research")
    def research(
        payload: ResearchRequest, request: Request, x_api_key: str | None = Header(default=None)
    ) -> dict[str, Any]:
        require_auth(request, x_api_key)
        llm = make_llm()
        research_agent = get_agent("research")
        backend = research_agent.search_backend.get_backend(
            provider=settings.research_search_provider
        )
        report, sqs = run_guarded(
            "research",
            lambda: research_agent.run_research(
                payload.question,
                max_replan_cycles=payload.max_replan_cycles,
                llm=llm,
                backend=backend,
            ),
        )
        return {
            "report": report,
            "sub_questions": [
                {"text": s.text, "status": s.status, "answer": s.answer, "sources": s.sources}
                for s in sqs
            ],
            "meta": meta(
                request.headers.get("x-request-id", ""),
                getattr(backend, "backend_name", "mock"),
                llm,
            ),
        }

    app.state.settings = settings
    app.state.metrics = metrics
    return app


try:
    app = create_app()
except Exception:  # e.g. fastapi missing in a core-only install: import still works for tools
    app = None  # type: ignore[assignment]
    logger.warning("ai_agents.service unavailable (install the 'service' extra)", exc_info=True)

__all__ = ["create_app", "app", "Settings"]
