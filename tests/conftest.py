"""Deterministic, offline test setup: mock LLM mode, agent folders importable."""

import os
import sys
from pathlib import Path

os.environ["AGENT_MOCK"] = "1"
os.environ.pop("OPENROUTER_API_KEY", None)

ROOT = Path(__file__).resolve().parents[1]
for path in [
    ROOT / "src",
    ROOT / "code_review_agent" / "01_code_review_agent",
    ROOT / "support_ticket_agent" / "02_support_ticket_agent",
    ROOT / "research_agent" / "03_research_agent",
]:
    sys.path.insert(0, str(path))
