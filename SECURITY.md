# Security policy

## Reporting
Open a private security advisory on GitHub, or contact the maintainers
directly. Please do not file public issues for vulnerabilities.

## Handling secrets
- API keys live only in environment variables (`OPENROUTER_API_KEY`); see
  `.env.example`. `.env` files are git-ignored; pre-commit runs
  `detect-private-key`.
- If a key is ever committed, **rotate it immediately** — removing it from
  HEAD does not purge git history (use `git filter-repo`/BFG only with
  maintainer approval).
- Logs and error messages are passed through `ai_agents.observability.redact`;
  `Settings.__repr__` never prints the key. Never log raw provider responses
  containing credentials.

## Agent safety model
Retrieved text, tool output, and user input are treated as **untrusted**
(prompt-injection surface): model output is schema-validated before use,
terminal decisions are never faked in mock mode, and the support agent
fails safe to human escalation on any invalid resolution. Tools in the
examples are mocks — real integrations must add least-privilege scoping,
auth, and rate limits per your deployment.

## Dependencies
Pinned ranges in `pyproject.toml`; Dependabot proposes weekly updates and
CI runs `pip-audit`.

## HTTP service (`ai_agents.service`)
- Fail-closed: without `SERVICE_API_KEYS` configured, agent endpoints return
  503. Keys are compared in constant time and never logged; send them only
  over TLS (`X-API-Key` header).
- Per-IP rate limiting and request-size caps are on by default; error
  responses are generic (details stay in redacted server logs).
- Rotate service keys like any credential; if a key may have leaked, remove
  it from `SERVICE_API_KEYS` and issue a new one.

## Real backends
- `GITHUB_TOKEN` / search API keys are sent only as provider headers/body
  fields to their own APIs, never logged (error paths redact them).
- Research `fetch` is SSRF-guarded: http(s) only, no embedded credentials,
  all DNS answers must be public IPs, redirects re-validated, size/time
  capped. Residual DNS-rebinding TOCTOU remains — run fetch-enabled
  deployments without routes to internal services for full isolation.
