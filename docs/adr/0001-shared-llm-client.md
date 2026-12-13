# ADR 0001 — One canonical LLM client, per-folder shims

**Status:** accepted · **Context:** `llm_client.py` existed as three
byte-identical copies (167 lines each). Every reliability fix (e.g. the
HTTP-404 crash found in the audit) would have had to land three times and
would inevitably drift.

**Decision:** a single canonical implementation in `src/ai_agents/`
(installable package), with each agent folder keeping a 19-line
`llm_client.py` shim that re-exports it and adds `src/` to `sys.path` when
the package is not installed.

**Consequences:** `python agent.py …` from each folder and
`from llm_client import LLMClient` keep working unchanged; the dashboard
subprocess invocations are unaffected; fixes land once. Trade-off: running
from a folder relies on the shim's path fallback if the package was never
installed — documented in the shim and root README.
