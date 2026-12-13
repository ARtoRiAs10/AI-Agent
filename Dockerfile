# syntax=docker/dockerfile:1
# Production service image: locked deps, non-root, health-checked.
FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /build
COPY requirements-service.lock pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir -r requirements-service.lock && pip install --no-cache-dir --no-deps .

FROM python:3.12-slim AS runtime
ENV PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:$PATH"
WORKDIR /app
RUN useradd --create-home agent
COPY --from=builder /opt/venv /opt/venv
COPY --chown=agent src ./src
COPY --chown=agent code_review_agent ./code_review_agent
COPY --chown=agent support_ticket_agent ./support_ticket_agent
COPY --chown=agent research_agent ./research_agent
USER agent
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=10s --retries=3 --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=5)"
CMD ["uvicorn", "ai_agents.service:app", "--host", "0.0.0.0", "--port", "8000"]
