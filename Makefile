.PHONY: help install install-dashboard lint format type test bench smoke clean
help:
	@grep -E '^[a-z-]+:' Makefile | cut -d: -f1
install:
	pip install -e ".[dev]"
install-dashboard:
	pip install -e ".[dashboard,dev]"
lint:
	ruff check . && ruff format --check .
format:
	ruff check --fix . && ruff format .
type:
	mypy
test:
	AGENT_MOCK=1 pytest --cov=ai_agents --cov-report=term-missing
bench:
	python benchmarks/benchmark.py
smoke:
	(cd code_review_agent/01_code_review_agent && AGENT_MOCK=1 python agent.py sample_pr.diff)
	(cd support_ticket_agent/02_support_ticket_agent && AGENT_MOCK=1 python agent.py)
	(cd research_agent/03_research_agent && AGENT_MOCK=1 python agent.py "Should we enter the SEA food delivery market?")
clean:
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
