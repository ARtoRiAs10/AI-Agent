# AI Agents — production-grade LLM agent examples

Three small, runnable **LLM agent** applications on one shared, hardened
OpenRouter client. Each agent has a CLI and a Streamlit dashboard, and runs
fully offline in deterministic mock mode when no API key is set.

| Agent | Folder | What it does |
|---|---|---|
| 🔍 Code Review Agent | [`code_review_agent/01_code_review_agent`](code_review_agent/01_code_review_agent) | Triages PR-diff files into quick pass vs. deep investigation (tool-assisted), emits structured severity-tagged comments |
| 🎫 Support Ticket Agent | [`support_ticket_agent/02_support_ticket_agent`](support_ticket_agent/02_support_ticket_agent) | Gathers KB/order/account facts with tools, then resolves a ticket or escalates to a human — with a fail-safe escalate on any invalid/incomplete decision |
| 🔎 Research Agent | [`research_agent/03_research_agent`](research_agent/03_research_agent) | Plan → execute → reflect loop over web-search tools, compiles a cited markdown report |

**Detected project type (see [`AUDIT.md`](AUDIT.md)):** LLM/agent apps
(primary), CLIs + Streamlit dashboards (secondary). Upgraded per the
domain-adaptive production-grade playbook: universal baseline + Module D
(LLM/agent) + Module G (CLI).

```mermaid
flowchart LR
    subgraph agents[Agents — unchanged CLIs]
        CR[Code Review]
        ST[Support Tickets]
        RA[Research]
    end
    subgraph core[src/ai_agents]
        LC[LLMClient<br/>retries · fallback · usage]
        CFG[Settings<br/>typed env config]
        OBS[Logging + redaction]
    end
    CR & ST & RA --> LC
    LC --> CFG
    LC --> OBS
    LC -->|OpenRouter API<br/>or offline mock| EXT[(provider / mock)]
    CR --> D1[Streamlit dashboards]
    ST --> D1
    RA --> D1
```

## Quick start (clean clone)

```bash
git clone <this-repo> && cd AI-Agent
pip install -e ".[dev]"            # core + test/lint tooling (Python ≥3.11)
# dashboards only:  pip install -e ".[dashboard,dev]"

# Offline smoke — no API key needed (mock mode):
python code_review_agent/01_code_review_agent/agent.py code_review_agent/01_code_review_agent/sample_pr.diff
python support_ticket_agent/02_support_ticket_agent/agent.py
python research_agent/03_research_agent/agent.py "Should we enter the Southeast Asian food delivery market?"
# …or simply:  make smoke
```

> Running an agent from inside its own folder (`cd … && python agent.py …`)
> also works — per-folder `llm_client.py` shims locate the shared package.

### Live mode (optional)

```bash
export OPENROUTER_API_KEY=sk-or-v1-...     # free key: https://openrouter.ai/keys
export OPENROUTER_MODEL=<a model slug you have verified>   # pinned via env, never in code
export OPENROUTER_FALLBACK_MODEL=<optional slug tried on HTTP 404>
python code_review_agent/01_code_review_agent/agent.py code_review_agent/01_code_review_agent/sample_pr.diff
```

⚠️ **Known upstream issue found during the audit:** the previous default
free model now returns HTTP 404, which crashed all three agents at baseline.
The client now retries transient errors, can fall back to a model *you*
configure (`OPENROUTER_FALLBACK_MODEL` — no slug is guessed), and otherwise
fails with an actionable message and exit code 2 (no traceback). Live-model
quality/availability must be re-verified per slug; mock-mode output is a
placeholder/fail-safe, never a real decision.

## Configuration

All config is environment-driven and validated at startup (fail-fast).
Copy [`.env.example`](.env.example) for the full list.

| Variable | Default | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` | — (mock mode if unset) | Provider key (secret; never committed/logged) |
| `OPENROUTER_MODEL` | see `src/ai_agents/config.py` | Model slug (verify availability before use) |
| `OPENROUTER_FALLBACK_MODEL` | — | Tried once if the primary model returns 404 |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | OpenAI-compatible endpoint |
| `AGENT_MOCK=1` | off | Force offline mock mode even with a key |
| `AGENT_TIMEOUT_S` | 60 (1–600) | Per-request timeout |
| `AGENT_MAX_RETRIES` | 3 (0–10) | Retries on 429/5xx/network errors, backoff+jitter |
| `AGENT_MAX_TURNS` | 8 (1–50) | Max tool-loop turns per call (agent loop limit) |
| `GITHUB_REPO` | — (mock repo) | `owner/repo` → real GitHub content/blame/search tools |
| `GITHUB_TOKEN` | — | GitHub token (header only, never logged) |
| `RESEARCH_SEARCH_PROVIDER` | `mock` | `brave` \| `tavily` \| `duckduckgo` for real web search |
| `RESEARCH_SEARCH_API_KEY` | — | Brave/Tavily key (or `BRAVE_API_KEY`/`TAVILY_API_KEY`) |
| `SUPPORT_DATA_DIR` | — | JSON KB/orders/accounts for the support agent |

## Development

```bash
make install     # pip install -e ".[dev]"
make lint        # ruff check + format check
make type        # mypy --strict on src/ai_agents
make test        # pytest with coverage (offline; AGENT_MOCK=1)
make bench       # before/after benchmarks -> BENCHMARKS.md + benchmarks/results.json
make smoke       # all three CLIs end-to-end, offline
pre-commit install   # optional: ruff + secret/whitespace hooks (.pre-commit-config.yaml)
```

CI (`.github/workflows/ci.yml`) runs lint, format check, strict types,
tests on Python 3.11–3.13, a `pip-audit` pass, and the offline CLI smoke —
on every push/PR. Dependabot proposes weekly pip + Actions updates.

Docker (production service image, non-root, health-checked, locked deps):
`docker build -t ai-agents:prod .`


## 🚀 Public production service (HTTP API)

The CLIs/dashboards are for local use. For a public deployment run the
hardened HTTP service (FastAPI via the `service` extra):

```bash
pip install -e ".[service,observability]"
export SERVICE_API_KEYS="$(openssl rand -hex 32)"     # required — fail-closed without it
export OPENROUTER_API_KEY=sk-or-v1-...                 # omit + AGENT_MOCK=1 for offline
export OPENROUTER_MODEL=meta/muse-ember-1.1:free       # verified live w/ tool-calling at upgrade time
uvicorn ai_agents.service:app --host 0.0.0.0 --port 8000
# or:  docker build -t ai-agents:prod . && docker run -p 8000:8000 --env-file .env ai-agents:prod
```

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /healthz` | none | Liveness |
| `GET /readyz` | none | Readiness (configured + agents loadable; never calls the provider) |
| `GET /metrics` | API key | Prometheus-text counters |
| `POST /v1/code-review` | `X-API-Key` | `{diff}` → structured review |
| `POST /v1/support/resolve` | `X-API-Key` | ticket → resolve/escalate (fail-safe) |
| `POST /v1/research` | `X-API-Key` | `{question}` → cited report |

Production properties: fail-closed auth (no keys configured ⇒ 503, never
open), constant-time key comparison, per-IP rate limiting
(`SERVICE_RATE_LIMIT_PER_MINUTE`), request-size caps, generic error
responses (details logged server-side only, redacted), request-id
correlation, optional Sentry (`SENTRY_DSN`), lockfile-pinned dependencies
(`requirements.lock` / `requirements-service.lock`, blocking `pip-audit`
in CI). Terminate TLS and set `SERVICE_CORS_ORIGINS` at your reverse
proxy; the in-process rate limiter is per-replica — use a gateway/Redis
limiter when scaling horizontally.

**Backends:** code-review runs on the submitted diff and, with
`GITHUB_REPO=owner/repo` (+ optional `GITHUB_TOKEN`), fetches real file
content/blame/search from the GitHub API (verified live); research uses
Brave/Tavily/DuckDuckGo when `RESEARCH_SEARCH_PROVIDER` selects one
(SSRF-guarded fetch; DuckDuckGo's unofficial endpoint bot-challenges some
IPs — prefer Brave/Tavily in production), else the mock index; support
reads operator JSON from `SUPPORT_DATA_DIR` when configured, else
built-in example data. Every response carries `meta.backend`
(`github:owner/repo` / provider name / `file` / `mock`) and
`meta.mock_mode`.

## 📊 Benchmark results — what was done, and by how much it improved

Full methodology + raw data: [`BENCHMARKS.md`](BENCHMARKS.md) ·
[`benchmarks/results.json`](benchmarks/results.json) · rerun with `make bench`.
Baselines are faithful replicas of the original algorithms with output
equivalence asserted in-script; LLM resilience uses fake transports.

| # | Feature | Before | After | Improvement |
|---|---|---|---|---|
| 1 | Diff parse (1,000 files / ~62k lines) | 27.44 ms | 19.12 ms | **+30.3% faster** |
| 2 | Triage, sensitive-heavy files (16 regex scans → substring scans) | 2.03 ms | 1.77 ms | **+12.8% faster** |
| 2b | Triage, benign files (no matches — worst case) | 159.83 ms | 4.16 ms | **+97.4% faster** |
| 3 | Success after transient 503×2 → 200 (retries w/ backoff) | 0% | 100% | **0% → 100%** |
| 4 | Success after model 404 (configured fallback) | 0% | 100% | **0% → 100%** |
| 5 | Mock mode faking terminal decision tool | 1× faked | 0× (fail-safe escalate) | correctness fix |
| 6 | LLM client duplication | 501 lines ×3 copies | 357 lines total (1 canonical + shims) | **duplication eliminated** |
| 7 | Core CLI install surface | 4 packages | 1 package (`requests`) | **−75%** |
| 8 | Tests / coverage of shared client package | 0 tests, 0% | 31 tests, 88% of `ai_agents` (incl. HTTP service) | new quality gate |

> Honest notes: diff-parse gains vary run-to-run (CPython optimises
> `str +=` at refcount 1; the list+join form removes the quadratic worst
> case). A single combined-regex triage was prototyped, measured ~9×
> *slower* in Python `re`, and rejected in favour of substring scans —
> the benchmark script documents this. Live-mode success depends on the
> model slug you configure and verify; see the Health note above.

## Repository layout

```
src/ai_agents/            canonical shared client, config, logging/redaction
code_review_agent/        agent 01 (+ dashboard, mock repo, sample diff)
support_ticket_agent/     agent 02 (+ dashboard, mock backend)
research_agent/           agent 03 (+ dashboard, mock web)
tests/                    unit + golden-eval tests (offline, deterministic)
evals/golden.json         golden expectations (triage; live ticket actions)
benchmarks/               benchmark harness + results.json
docs/adr/                 architecture decision records
AUDIT.md                  the production-grade audit this upgrade followed
```

## Docs

- [`AUDIT.md`](AUDIT.md) — detection evidence, baseline, P0/P1/P2 findings
- [`BENCHMARKS.md`](BENCHMARKS.md) — before/after numbers above, methodology
- [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`CHANGELOG.md`](CHANGELOG.md)
- [`docs/adr/0001-shared-llm-client.md`](docs/adr/0001-shared-llm-client.md)

## License

Apache-2.0 — see [`LICENSE`](LICENSE).
