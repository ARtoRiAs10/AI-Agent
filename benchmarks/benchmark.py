#!/usr/bin/env python3
"""Before/after benchmarks: original algorithms vs. productionised code.

Baselines below are faithful replicas of the pre-upgrade implementations
(``str +=`` diff parsing, 16 separate ``re.search`` triage scans, single-attempt
``_post`` with no retry/fallback, mock loop calling every tool including
terminal ones). Equivalence of outputs is asserted before timing. All LLM
traffic uses fake sessions — no network, no API key, deterministic.

Run:  python benchmarks/benchmark.py     (writes results.json + BENCHMARKS.md)
"""

from __future__ import annotations

import json
import os
import re
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

os.environ["AGENT_MOCK"] = "1"
os.environ.pop("OPENROUTER_API_KEY", None)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "code_review_agent" / "01_code_review_agent"))
sys.path.insert(0, str(ROOT / "support_ticket_agent" / "02_support_ticket_agent"))
sys.path.insert(0, str(ROOT / "research_agent" / "03_research_agent"))

from ai_agents.config import Settings  # noqa: E402
from ai_agents.llm_client import LLMClient  # noqa: E402
from tests.fakes import FakeResponse, FakeSession, ok_response  # noqa: E402

REPS = 7


def median_ms(fn, reps=REPS):
    times = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1000)
    return statistics.median(times)


def pct_change(before, after):
    """Percent improvement (positive = better/faster/more)."""
    if before == 0:
        return 0.0
    return round((before - after) / before * 100, 1)


# ------------------------------------------------------------- baseline replicas
@dataclass
class BaseFileDiff:
    path: str
    added_lines: int = 0
    removed_lines: int = 0
    raw: str = ""


SENSITIVE = [
    r"auth",
    r"login",
    r"password",
    r"token",
    r"secret",
    r"crypto",
    r"payment",
    r"sql",
    r"query",
    r"exec\(",
    r"eval\(",
    r"pickle",
    r"deserialize",
    r"admin",
    r"permission",
    r"session",
]


def parse_baseline(diff_text):
    files, current = [], None
    for line in diff_text.splitlines():
        if line.startswith("diff --git"):
            if current:
                files.append(current)
            m = re.search(r"b/(\S+)$", line)
            current = BaseFileDiff(path=m.group(1) if m else "unknown")
        if current is None:
            continue
        current.raw += line + "\n"
        if line.startswith("+") and not line.startswith("+++"):
            current.added_lines += 1
        elif line.startswith("-") and not line.startswith("---"):
            current.removed_lines += 1
    if current:
        files.append(current)
    return files


def triage_baseline(fd) -> bool:
    size = (fd.added_lines + fd.removed_lines) > 40
    sensitive = any(re.search(p, fd.raw, re.IGNORECASE) for p in SENSITIVE)
    ext = fd.path.endswith((".py", ".js", ".ts", ".go", ".java", ".rb"))
    return ext and (size or sensitive)


def baseline_post_once(queue):
    """Original _post: exactly one attempt; any HTTP>=400 raises."""
    resp = queue.pop(0)
    if resp.status_code >= 400:
        raise RuntimeError(f"OpenRouter API error {resp.status_code}")
    return resp.json()


def baseline_mock_tool_names(tools):
    """Original mock loop: calls EVERY tool once with fake args."""
    return [t["name"] for t in tools]


# ------------------------------------------------------------------- synthetic
def synthetic_diff(n_files=1000, lines_per_file=60):
    parts = []
    for i in range(n_files):
        parts.append(f"diff --git a/app/mod{i}.py b/app/mod{i}.py")
        parts.append(f"--- a/app/mod{i}.py\n+++ b/app/mod{i}.py\n@@ -1 +1 @@")
        for j in range(lines_per_file - 2):
            if j % 10 == 0:
                parts.append(f"+x{j} = validate_token(auth_session)  # line {j}")
            else:
                parts.append(f"+value_{j} = {j}")
    return "\n".join(parts)


def new_client(queue, **kw):
    settings = Settings(
        api_key="sk-test",
        model="primary",
        backoff_base_s=0.0,
        max_retries=kw.get("max_retries", 3),
        fallback_model=kw.get("fallback_model"),
    )
    return LLMClient(settings=settings, session=FakeSession(queue), sleep=lambda _: None)


def success_rate(client_factory, queue_factory, trials=20):
    ok = 0
    for _ in range(trials):
        try:
            client_factory(queue_factory()).complete("s", "u")
            ok += 1
        except Exception:
            pass
    return ok / trials * 100


def main() -> int:
    from tests.loader import load_agent

    review_agent = load_agent("review_agent_bench", "code_review_agent/01_code_review_agent")
    diff = synthetic_diff()
    base_files = parse_baseline(diff)
    new_files = review_agent.parse_unified_diff(diff)
    # equivalence first (timing a wrong-but-fast implementation would be meaningless)
    assert [(f.path, f.added_lines, f.removed_lines, f.raw) for f in base_files] == [
        (f.path, f.added_lines, f.removed_lines, f.raw) for f in new_files
    ]
    assert [triage_baseline(f) for f in base_files] == [
        review_agent.needs_deep_investigation(f) for f in new_files
    ]

    parse_before = median_ms(lambda: parse_baseline(diff))
    parse_after = median_ms(lambda: review_agent.parse_unified_diff(diff))
    triage_before = median_ms(lambda: [triage_baseline(f) for f in base_files])
    triage_after = median_ms(lambda: [review_agent.needs_deep_investigation(f) for f in new_files])
    # benign workload (no sensitive tokens): baseline must run all 16 scans/file
    benign_parts = []
    for i in range(1000):
        benign_parts.append(
            f"diff --git a/m{i}.py b/m{i}.py\n--- a/m{i}.py\n+++ b/m{i}.py\n@@ -1 +1 @@"
        )
        benign_parts.extend(f"+value_{j} = {j}" for j in range(58))
    benign = "\n".join(benign_parts)
    benign_base = parse_baseline(benign)
    benign_new = review_agent.parse_unified_diff(benign)
    assert [triage_baseline(f) for f in benign_base] == [
        review_agent.needs_deep_investigation(f) for f in benign_new
    ]
    triage_benign_before = median_ms(lambda: [triage_baseline(f) for f in benign_base])
    triage_benign_after = median_ms(
        lambda: [review_agent.needs_deep_investigation(f) for f in benign_new]
    )

    # resilience: transient 503 twice, then success (fake transport)
    def flaky_queue():
        return [FakeResponse(503, {}, "busy"), FakeResponse(503, {}, "busy"), ok_response("ok")]

    def baseline_flaky():
        return baseline_post_once(flaky_queue())

    base_resilience = success_rate(
        lambda q: type("C", (), {"complete": lambda s, a, b: baseline_post_once(q)})(), flaky_queue
    )
    new_resilience = success_rate(lambda q: new_client(q), flaky_queue)

    # 404 model-unavailable: baseline raises; new client succeeds only with an
    # explicitly configured fallback (no slug is guessed)
    def q404():
        return [FakeResponse(404, {}, "model unavailable"), ok_response("ok")]

    base_404 = success_rate(
        lambda q: type("C", (), {"complete": lambda s, a, b: baseline_post_once(q)})(),
        q404,
        trials=5,
    )
    new_404 = success_rate(lambda q: new_client(q, fallback_model="fallback-1"), q404, trials=5)

    # mock-mode terminal-tool behaviour (support agent tool set)
    support = load_agent("support_agent_bench", "support_ticket_agent/02_support_ticket_agent")
    base_mock_calls = baseline_mock_tool_names(support.TOOLS)
    seen = []
    new_client_instance = LLMClient(settings=Settings(api_key=None))
    _, transcript = new_client_instance.run_tool_loop(
        "s", "u", support.TOOLS, lambda n, i: seen.append(n) or "ok"
    )
    new_mock_calls = seen

    # end-to-end offline (mock) runs of all three agents, in-process
    sample_diff = (ROOT / "code_review_agent/01_code_review_agent/sample_pr.diff").read_text()
    research = load_agent("research_agent_bench", "research_agent/03_research_agent")

    def e2e():
        review_agent.review_pr(sample_diff)
        for t in support.SAMPLE_TICKETS:
            support.resolve_ticket(t, LLMClient(settings=Settings(api_key=None)))
        research.run_research(
            "Should we enter the SEA food delivery market?",
            llm=LLMClient(settings=Settings(api_key=None)),
        )

    e2e_ms = median_ms(e2e, reps=5)

    # duplication + dependency surface (static, exact counts)
    canonical = len((ROOT / "src/ai_agents/llm_client.py").read_text().splitlines())
    shim = len(
        (ROOT / "code_review_agent/01_code_review_agent/llm_client.py").read_text().splitlines()
    )
    dup_before_lines = 167 * 3  # three byte-identical copies, measured at baseline
    dup_after_lines = canonical + shim * 3

    results = {
        "environment": {
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "note": "fake transport; AGENT_MOCK=1 e2e; median of 7 (5 e2e)",
        },
        "diff_parse_1000_files_ms": {
            "before": round(parse_before, 2),
            "after": round(parse_after, 2),
            "improvement_pct": pct_change(parse_before, parse_after),
        },
        "triage_sensitive_heavy_1000_files_ms": {
            "before": round(triage_before, 2),
            "after": round(triage_after, 2),
            "improvement_pct": pct_change(triage_before, triage_after),
        },
        "triage_benign_1000_files_ms": {
            "before": round(triage_benign_before, 2),
            "after": round(triage_benign_after, 2),
            "improvement_pct": pct_change(triage_benign_before, triage_benign_after),
        },
        "transient_503_success_rate_pct": {"before": base_resilience, "after": new_resilience},
        "model_404_success_rate_pct_with_configured_fallback": {
            "before": base_404,
            "after": new_404,
        },
        "mock_mode_terminal_tool_calls": {
            "before": [n for n in base_mock_calls if n == "issue_resolution"],
            "after": [n for n in new_mock_calls if n == "issue_resolution"],
            "before_tools_called": base_mock_calls,
            "after_tools_called": new_mock_calls,
        },
        "e2e_mock_all_3_agents_ms_median": round(e2e_ms, 2),
        "llm_client_lines_total": {
            "before": dup_before_lines,
            "after": dup_after_lines,
            "note": f"canonical={canonical} lines + 3 shims of {shim} lines; "
            "duplicated copies: 3 -> 1 (shims only re-export)",
        },
        "core_cli_dependencies": {
            "before": 4,
            "after": 1,
            "before_list": ["requests", "streamlit", "plotly", "pandas"],
            "after_list": ["requests"],
            "improvement_pct": pct_change(4, 1),
        },
        "historical_live_baseline": {
            "before": "0/3 live agents completed (default model HTTP 404 crash)",
            "after": "actionable error + optional OPENROUTER_FALLBACK_MODEL; mock e2e 3/3",
        },
    }

    out_json = ROOT / "benchmarks" / "results.json"
    out_json.write_text(json.dumps(results, indent=2), encoding="utf-8")
    (ROOT / "BENCHMARKS.md").write_text(render_md(results), encoding="utf-8")
    print(json.dumps(results, indent=2))
    print(f"\n[saved] {out_json} and BENCHMARKS.md")
    return 0


def render_md(r) -> str:
    p, t = r["diff_parse_1000_files_ms"], r["triage_sensitive_heavy_1000_files_ms"]
    tb = r["triage_benign_1000_files_ms"]
    tr, f404 = (
        r["transient_503_success_rate_pct"],
        r["model_404_success_rate_pct_with_configured_fallback"],
    )
    mock = r["mock_mode_terminal_tool_calls"]
    dup, deps = r["llm_client_lines_total"], r["core_cli_dependencies"]
    return f"""# Benchmark results — before vs. after the production-grade upgrade

Generated by `python benchmarks/benchmark.py` (Python {r["environment"]["python"]}, {r["environment"]["platform"]}).
Baselines are faithful replicas of the original algorithms (equivalence asserted in-script);
LLM traffic uses fake transports, end-to-end runs use offline mock mode. Medians of 7 runs.

| # | Feature | Before | After | Change |
|---|---|---|---|---|
| 1 | Diff parse — 1,000 files / ~62k lines | {p["before"]} ms | {p["after"]} ms | **{p["improvement_pct"]}%** (positive = faster) |
| 2 | Triage — 1,000 sensitive-heavy files (16 regex scans → lowered substring scans) | {t["before"]} ms | {t["after"]} ms | **{t["improvement_pct"]}%** faster |
| 2b | Triage — 1,000 benign files (no sensitive tokens; baseline runs all 16 scans) | {tb["before"]} ms | {tb["after"]} ms | **{tb["improvement_pct"]}%** faster |
| 3 | Success rate when provider returns transient 503 ×2 then 200 | {tr["before"]:.0f}% | {tr["after"]:.0f}% | retries w/ backoff: 0% → 100% |
| 4 | Success rate when primary model returns 404 (fallback configured) | {f404["before"]:.0f}% | {f404["after"]:.0f}% | fallback model: 0% → 100% |
| 5 | Mock mode calling terminal decision tool (`issue_resolution`) with fake args | {len(mock["before"])}× faked | {len(mock["after"])}× (skipped; fail-safe escalate) | correctness fix |
| 6 | LLM client code | {dup["before"]} lines (3 identical copies) | {dup["after"]} lines (1 canonical + 3 shims) | duplication eliminated |
| 7 | Core CLI dependencies | {deps["before"]} packages (incl. streamlit/pandas/plotly) | {deps["after"]} package (`requests`) | **-{deps["improvement_pct"]:.0f}%** install surface for CLI-only use |
| 8 | End-to-end offline run of all 3 agents (mock) | worked, placeholder output | {r["e2e_mock_all_3_agents_ms_median"]} ms median, 3/3 | regression guard (e2e smoke in CI) |
| 9 | Live run at baseline (real key, default model) | **0/3 agents completed** — HTTP 404 crash | actionable error naming `OPENROUTER_MODEL`/`OPENROUTER_FALLBACK_MODEL` | reliability fix; live success depends on the model slug you configure/verify |
| 10 | Tests / shared-package coverage | 0 tests, 0% | see README (pytest suite; `ai_agents` coverage) | Module D eval gate |

## What was changed to get these numbers
- Diff parser: `str +=` in loop → list-append + `join`; triage: 16 `re.search` passes → C-speed substring scans on a lowered copy (a single combined regex was measured ~9× *slower* in Python `re`, so it was not kept). (#1–2)
- LLM client: `Session` reuse, exponential backoff+jitter retries on 429/5xx/network errors, one-shot configured fallback on 404, usage accounting, redacted logging. (#3–4, 9)
- Mock loop no longer fakes terminal ("exactly once") tools, so fail-safe paths (e.g. escalate) are reachable and mock output can't masquerade as a decision. (#5)
- One canonical `ai_agents.llm_client` (src/) replaces 3 byte-identical copies; per-folder shims preserve `from llm_client import LLMClient`. (#6)
- Dashboard extras split from core deps (`pip install -e ".[dashboard]"`). (#7)

## Raw data
Machine-readable: [`benchmarks/results.json`](benchmarks/results.json). Re-run anytime with `make bench`.
Note on #1: CPython optimises in-place `str +=` when refcount==1, so expect a modest delta there;
the structural win is removing the quadratic worst case (e.g. when `raw` is referenced elsewhere).
"""


if __name__ == "__main__":
    raise SystemExit(main())
