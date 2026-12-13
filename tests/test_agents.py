"""Unit + golden-eval tests for the three agents (offline, deterministic)."""

import json

from tests.loader import ROOT, load_agent

review = load_agent("review_agent", "code_review_agent/01_code_review_agent")
support = load_agent("support_agent", "support_ticket_agent/02_support_ticket_agent")
research = load_agent("research_agent", "research_agent/03_research_agent")

SAMPLE_DIFF = (ROOT / "code_review_agent/01_code_review_agent/sample_pr.diff").read_text()
GOLDEN = json.loads((ROOT / "evals" / "golden.json").read_text())


# ---------------------------------------------------------------- code review
def test_parse_counts_and_paths():
    files = review.parse_unified_diff(SAMPLE_DIFF)
    assert [f.path for f in files] == [
        "app/auth/login.py",
        "app/api/orders.py",
        "app/utils/strings.py",
    ]
    assert files[0].added_lines == 7 and files[0].removed_lines == 0
    assert files[2].added_lines == 2 and files[2].removed_lines == 2


def test_triage_golden():
    files = review.parse_unified_diff(SAMPLE_DIFF)
    modes = {f.path: review.needs_deep_investigation(f) for f in files}
    assert modes == {e["path"]: e["deep"] for e in GOLDEN["code_review_triage"]}


def test_triage_signals_separately():
    big = review.FileDiff(path="a.py", added_lines=50, raw="+x=1\n")
    assert review.needs_deep_investigation(big)  # size signal
    md = review.FileDiff(path="README.md", added_lines=99, raw="+auth token\n")
    assert not review.needs_deep_investigation(md)  # non-source extension


def test_sanitize_comments_drops_invalid():
    clean, dropped = review.sanitize_comments(
        [
            {"line_hint": "1", "severity": "high", "category": "bug", "comment": "real"},
            {"severity": "critical", "category": "bug", "comment": "bad severity"},
            {"severity": "low", "category": "bug", "comment": "  "},
            "not-a-dict",
        ]
    )
    assert len(clean) == 1 and dropped == 3


def test_review_pr_mock_end_to_end():
    report = review.review_pr(SAMPLE_DIFF)
    assert [f["review_mode"] for f in report["files"]] == [
        "deep_investigation",
        "deep_investigation",
        "quick_pass",
    ]
    assert report["dropped_invalid_comments"] == 0


def test_review_cli_missing_file_exit_2(capsys):
    assert review.main(["/nonexistent/x.diff"]) == 2
    assert "cannot read diff" in capsys.readouterr().err


# ---------------------------------------------------------------- support agent
def test_support_validation_fails_safe():
    assert support.validate_resolution(None)["action"] == "escalate"
    assert (
        support.validate_resolution({"action": "resolve", "customer_message": "  "})["action"]
        == "escalate"
    )
    assert support.validate_resolution({"action": "charge_card"})["action"] == "escalate"
    ok = support.validate_resolution({"action": "resolve", "customer_message": "hi"})
    assert ok == {"action": "resolve", "customer_message": "hi"}
    esc = support.validate_resolution(
        {"action": "escalate", "escalation_summary": {"reason": "r", "priority": "bogus"}}
    )
    assert esc["escalation_summary"]["priority"] == "medium"


def test_support_mock_never_fakes_resolution():
    # In mock mode issue_resolution is skipped -> fail-safe escalate (by design)
    for ticket in support.SAMPLE_TICKETS:
        result, transcript = support.resolve_ticket(ticket, support.LLMClient())
        assert result["action"] == "escalate"
        assert "issue_resolution" not in [t["tool"] for t in transcript]


def test_support_mock_backend_facts():
    import mock_backend

    assert "processing >5" in mock_backend.search_kb("shipping delay")
    assert "O-9001" in mock_backend.get_order_status("O-9001")
    assert "No account" in mock_backend.get_customer_account("C-nope")


# ---------------------------------------------------------------- research agent
class StubLLM:
    mock = True
    usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    def __init__(self, reply):
        self.reply = reply

    def complete(self, system, user, max_tokens=1500):
        return self.reply


def test_llm_json_raw_decode():
    assert research.llm_json(StubLLM('prose ["a", "b"] trailing [junk]'), "s", "u") == ["a", "b"]
    assert research.llm_json(StubLLM('{"k": 1} {"k": 2}'), "s", "u") == {"k": 1}
    assert research.llm_json(StubLLM("no json"), "s", "u") is None


def test_research_mock_end_to_end():
    report, sqs = research.run_research(
        "Should we enter the SEA food delivery market?", llm=research.LLMClient()
    )
    assert len(sqs) >= 4
    assert all(sq.status in {"answered", "missing"} for sq in sqs)
    assert isinstance(report, str) and report


def test_research_sources_deduped():
    sq = research.SubQuestion(text="q?")
    research.answer_subquestion(research.LLMClient(), sq)
    urls = [s["url"] for s in sq.sources]
    assert len(urls) == len(set(urls)) and len(urls) <= 3
