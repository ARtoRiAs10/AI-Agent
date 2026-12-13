# Audit — production-grade upgrade

> **Assumptions (user unreachable for questions):** audit + safe fixes only; no new
> paid dependencies; no feature add-ons (payments/i18n/auth out of scope); default
> stage = small-team/internal production; existing CLIs (`python agent.py …` inside
> each sub-folder) and Streamlit dashboards must keep working unchanged.

## Detected type(s) with evidence

| Type | Evidence | Role |
|---|---|---|
| **LLM app / agent (Module D)** | `llm_client.py` ×3 (OpenRouter tool-use loop), tool schemas + agent loops in every `agent.py`, mock retrieval backends | **Primary** |
| Library/CLI (Module G) | three `agent.py` CLIs with `argparse`-style `sys.argv` entry points, per-folder `requirements.txt` | Secondary |
| Web dashboard (Module A, partial) | `dashboard.py` Streamlit apps (visualisation only; no server/auth/data layer) | Secondary |

## Baseline results (2026 run, Python 3.14, offline mock + one live attempt)

| Check | Result |
|---|---|
| Live run (key set, default model) | ❌ **0/3 agents complete** — `404 … This model is unavailable for free`, uncaught `RuntimeError`, process exits 1 |
| Offline mock run (key unset) | ✅ 3/3 complete (place-holder output only) |
| Tests | ❌ none exist; coverage **0 %** |
| Lint (ruff `E,F`) | ❌ 128 errors repo-wide |
| Type check | ❌ no config/tooling (`mypy` absent) |
| Dependencies | ❌ `>=` floors only, duplicated in 3 identical files, no lock/pin policy |
| CI/CD, pre-commit, `.gitignore` | ❌ none (`__pycache__/` shows as untracked) |
| Secrets in repo/history scan | ✅ no real keys found (placeholders only); no `.env` tracked |
| Duplication | ❌ `llm_client.py` byte-identical ×3 (167 lines × 3 = 501) |

## Findings

### P0 — broken / security
| # | Finding | File(s) | Impact | Fix | Effort |
|---|---|---|---|---|---|
| P0-1 | Default free model now returns 404; no retry, no fallback, crash with traceback | `*/llm_client.py:_post` | Live mode 0 % success | Retry transient errors, optional fallback model (`OPENROUTER_FALLBACK_MODEL`), actionable error, graceful CLI exit | M |
| P0-2 | No `.env.example`; key handling undocumented beyond README snippets | repo root | Misconfiguration / accidental secret commits | `.env.example`, `.gitignore` (`.env`, caches), redacted logging | S |

### P1 — reliability / correctness / quality
| # | Finding | File(s) | Impact | Fix | Effort |
|---|---|---|---|---|---|
| P1-1 | `llm_client.py` triplicated byte-for-byte | all three agents | Any fix must be made ×3; drift guaranteed | One canonical `ai_agents.llm_client`, per-folder shims keep old imports working | M |
| P1-2 | Mock loop calls *every* tool once with fake `"example"` args — including terminal tools (`submit_review_comments`, `issue_resolution`) | `llm_client.py:_mock_tool_loop` | Fake decisions recorded as if real; support agent's fail-safe unreachable in mock | Skip terminal ("exactly once") tools in mock; read-only tools only | S |
| P1-3 | Hard-coded timeout (90 s), model, URL; no validation | `llm_client.py` | Silent misconfig, hangs | Typed `Settings` from env, fail-fast validation, per-request timeout config | M |
| P1-4 | No retries/backoff; new `requests.post` (new connection) per call | `llm_client.py` | Transient 429/5xx = crash; connection overhead | `Session` reuse, exponential backoff + jitter on 429/5xx/network | M |
| P1-5 | No tests / evals | repo | Regressions invisible | pytest unit + golden eval suite (Module D), coverage gate in CI | L |
| P1-6 | Triage re-scans file ×16 regexes; diff parser uses `str +=` in loop | `01…/agent.py` | O(16·n) scans; quadratic worst case | Lowered substring scans (C-speed, short-circuit); list-append + `join` | S |
| P1-7 | LLM output trusted blindly (comments/resolutions unvalidated) | `01…/agent.py`, `02…/agent.py` | Malformed/invalid severities & actions propagate to dashboards/users | Schema validation; drop invalid comments (counted), fail-safe escalate | M |
| P1-8 | Dashboards hard-code `python3`, no timeout, relative paths | `*/dashboard.py` | Fragile outside original cwd/OS | `sys.executable`, timeout, path anchored to dashboard dir, JSON error handling | S |
| P1-9 | `print` only; no token/cost accounting; API key could leak via error text | all | No observability (Module D) | Structured `logging`, redaction, usage counters (`calls`, tokens) | M |

### P2 — polish
| # | Finding | Fix |
|---|---|---|
| P2-1 | No root README/pyproject/CI/pre-commit/dependabot/Dockerfile | Add all; CI = ruff + mypy (shared pkg) + pytest + coverage |
| P2-2 | Generated `*_result.json`/`report.md` committed & stale-prone | `.gitignore` them (keep tracked copies? → untrack, regenerate via CLI) — *decided: keep files but document regeneration; untracking deferred to maintainer to avoid churn* |
| P2-3 | Dashboard deps forced on CLI-only users (streamlit/pandas/plotly) | Split requirements: core (`requests`) vs dashboard extras |
| P2-4 | `llm_json` greedy regex `\[.*\]` can swallow trailing text | `json.JSONDecoder.raw_decode` from first bracket |

## Questions for the user (defaults taken, see Assumptions)
1. Target stage: internal tool or public launch? (drives auth/rate-limiting — not added)
2. Preferred live model / fallback model slug? (env-configurable now; none guessed)
3. Should generated result JSONs stay tracked? (left as-is)

## Plan (phases, gated)
1. **Universal:** config, logging/redaction, retry+fallback client, shared package + shims, `.gitignore`/`.env.example`, pyproject/ruff/mypy/pre-commit, CI, Dependabot, Dockerfile, docs (README/CONTRIBUTING/SECURITY/CHANGELOG).
2. **Module D:** golden evals, output validation, mock-loop correctness, token accounting, limits (`AGENT_MAX_TURNS`).
3. **Module G:** argparse CLIs (back-compatible positionals), exit codes, `--help`.
4. **Benchmarks:** before/after numbers in `BENCHMARKS.md` + root `README.md`.


## Addendum — public production service tier (v1.1.0)
Decided tier: **public production service** (not just internal/demo).
Closed additionally: fail-closed authenticated HTTP service with rate
limiting/observability/readiness; verified live model default (re-verify
periodically — free-tier slugs change); 3.12 lockfiles + blocking
pip-audit; generated outputs untracked; Docker service health-verified.
Remaining operator responsibilities (cannot be closed in code): provision
real support/research backends + secrets via the deployment environment,
terminate TLS at a reverse proxy, use a shared (Redis/gateway) rate limiter
when horizontal scaling, and rotate any key ever committed to history.

## Addendum — real backends (v1.2.0)
GitHub content/blame/search verified live against a public repo.
Web search: Brave/Tavily implemented (operator key required, untested
live for lack of a key); DuckDuckGo implemented but verified to return a
202 bot-challenge from this environment — documented, not relied upon.
Safe-fetch SSRF guards unit-tested (private IPs, credentials, schemes).
