# Changelog

All notable changes follow [Keep a Changelog](https://keepachangelog.com/);
versioning is SemVer for the `ai_agents` package.

## [1.2.0] — Real backends (GitHub + web search)
### Added
- GitHub REST backend for code-review tools (content/blame-via-commits/search)
  when `GITHUB_REPO` is set; verified live against a public repository.
- Web search providers (Brave, Tavily, DuckDuckGo) + SSRF-guarded fetch for
  the research agent (`RESEARCH_SEARCH_PROVIDER`); keyless-provider
  misconfiguration falls back to mock with a warning, flagged in responses.
- Backend selection threaded through CLIs and the HTTP service
  (`meta.backend` now reports e.g. `github:owner/repo` / `brave`).

### Changed
- DuckDuckGo bot-challenge responses (HTTP 202) are handled explicitly.

## [1.1.0] — Public production service
### Added
- FastAPI service (`ai_agents.service`): fail-closed API-key auth, per-IP rate
  limiting, /healthz + /readyz + authenticated /metrics, request-id logging,
  size caps, generic errors, optional Sentry; Docker production image
  (multi-stage, locked deps, healthcheck) — verified end-to-end in Docker.
- Dependency lockfiles (python 3.12) + blocking `pip-audit` in CI.
- Operator file-backed support data via `SUPPORT_DATA_DIR`.
- Default model switched to `meta/muse-ember-1.1:free`, verified live
  (HTTP 200 + tool-calling) at upgrade time.

### Changed
- Generated `*_result.json` / `report.md` outputs untracked (git-ignored).

## [1.0.0] — Production-grade upgrade
### Added
- Canonical shared LLM client (`src/ai_agents`): typed env config (fail-fast),
  retries with backoff+jitter on 429/5xx/network errors, optional configured
  fallback model on HTTP 404, reusable session, token-usage accounting,
  structured logging with secret redaction.
- 23 offline tests + golden evals (`evals/golden.json`), 85% coverage of the
  shared package; benchmarks (`BENCHMARKS.md`, `benchmarks/`).
- Packaging (`pyproject.toml`, extras for dashboard/dev), CI (lint/type/test
  matrix 3.11–3.13, pip-audit, CLI smoke), pre-commit, Dependabot, Dockerfile
  (non-root, healthcheck), Makefile, `.env.example`, AUDIT/ADR docs.

### Changed
- Triplicated `llm_client.py` (×3 identical) → one canonical client +
  per-folder compatibility shims (`from llm_client import LLMClient` kept).
- Diff triage: 16 regex scans/file → lowered substring scans (up to 97.4%
  faster on benign files, measured); diff parser list-append + join.
- Core CLI deps split from dashboard deps (requests only; −75% surface).
- Dashboards: `sys.executable`, anchored paths, subprocess timeout.
- LLM output validation: review comments schema-checked (invalid dropped &
  counted); support resolutions fail safe to escalate.

### Fixed
- **P0:** live mode crashed 0/3 agents (default free model now HTTP 404, no
  retry/fallback) — now retries, optional configured fallback, actionable
  error, exit code 2 without traceback.
- Mock mode no longer calls terminal decision tools with fake arguments.

### Known limitations
- Live success depends on the model slug configured via `OPENROUTER_MODEL`
  (upstream free-tier availability changes); no fallback slug is guessed.
- Generated outputs are untracked.
- Support/research backends remain mock-backed unless operator data/backends are wired (service responses flag `meta.backend`).
