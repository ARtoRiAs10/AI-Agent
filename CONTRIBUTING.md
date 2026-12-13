# Contributing

## Setup
```bash
pip install -e ".[dev]"
pre-commit install   # optional but recommended
```

## Gates (must pass before merging)
```bash
make lint    # ruff check + format check
make type    # mypy --strict (src/ai_agents)
make test    # pytest, offline (AGENT_MOCK=1)
make bench   # refresh BENCHMARKS.md if you touch hot paths or the LLM client
make smoke   # all three CLIs end-to-end offline
```

## Conventions
- Conventional commits: `feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:`.
- No secrets, real data, or model weights in the repo — ever. Keys come from
  the environment (see `.env.example`); logs must go through `redact()`.
- LLM output is untrusted input: validate it (see `sanitize_comments` /
  `validate_resolution`) before it reaches users, dashboards, or PRs.
- Keep the old entry points working: `python agent.py …` inside each agent
  folder, and `from llm_client import LLMClient` (shims in each folder).
- New behaviour needs a test; new hot paths need a benchmark refresh.
- Machine-generated content (mock output, eval labels) is unreviewed until a
  human checks it — label it as such.

## Changing models/prompts
Pin model slugs via env (`OPENROUTER_MODEL`), never in code. Update
`evals/golden.json` expectations when a live-model change alters behaviour,
and re-run the golden tests.
