"""Back-compat shim: the canonical LLM client lives in ``ai_agents``
(repo-root ``src/ai_agents/llm_client.py``) so fixes land once, not 3×.

``python agent.py`` from this folder still works: the repo's ``src/`` is added
to ``sys.path`` if the package is not installed (``pip install -e .``).
"""

import sys
from pathlib import Path

try:
    from ai_agents.llm_client import LLMClient, LLMError
except ImportError:  # running uninstalled, straight from a sub-folder
    _src = Path(__file__).resolve().parents[2] / "src"
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
    from ai_agents.llm_client import LLMClient, LLMError

__all__ = ["LLMClient", "LLMError"]
