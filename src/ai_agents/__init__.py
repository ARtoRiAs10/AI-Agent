"""AI Agents — three runnable LLM-agent examples on one shared, hardened client."""

__version__ = "1.1.0"

from ai_agents.llm_client import LLMClient, LLMError

__all__ = ["LLMClient", "LLMError", "__version__"]
