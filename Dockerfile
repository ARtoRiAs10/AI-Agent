# syntax=docker/dockerfile:1
FROM python:3.12-slim AS runtime
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd --create-home agent && chown -R agent /app
USER agent
COPY --chown=agent code_review_agent ./code_review_agent
COPY --chown=agent support_ticket_agent ./support_ticket_agent
COPY --chown=agent research_agent ./research_agent
HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
  CMD python -c "import ai_agents; assert ai_agents.__version__"
ENTRYPOINT ["python", "-m", "ai_agents.cli"]
CMD []
