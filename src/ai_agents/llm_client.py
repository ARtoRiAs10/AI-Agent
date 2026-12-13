"""Shared OpenRouter (OpenAI-compatible) LLM client for all agents.

One canonical implementation (previously triplicated byte-for-byte in each
agent folder; those folders now ship a thin shim re-exporting this module).

Production behaviour vs. the original:
- typed/validated config (``ai_agents.config.Settings``), fail-fast;
- exponential-backoff retries with jitter on HTTP 429/5xx and network errors;
- optional one-shot fallback model on HTTP 404 when
  ``OPENROUTER_FALLBACK_MODEL`` is set (no model slug is guessed for you);
- a reusable ``requests.Session`` instead of a fresh connection per call;
- per-client usage accounting (calls + prompt/completion tokens);
- structured logging with secret redaction; actionable ``LLMError`` messages;
- offline mock mode (no key, or ``AGENT_MOCK=1``) that exercises read-only
  tools only — terminal tools ("call exactly once") are *not* faked, so each
  agent's fail-safe path stays reachable and mock output is never mistaken
  for a real decision.

Tool schemas keep the Anthropic-style shape the agents already use
(``{"name", "description", "input_schema"}``); they are converted to the
OpenAI ``tools`` format here.
"""

from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable
from typing import Any

import requests

from ai_agents.config import Settings
from ai_agents.observability import redact

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
TERMINAL_PREFIXES = ("submit_", "issue_")


class LLMError(RuntimeError):
    """Raised when the provider cannot fulfil a request (after retries)."""


def _is_terminal(tools: list[dict[str, Any]]) -> set[str]:
    terminal = set()
    for tool in tools:
        name = str(tool.get("name", ""))
        if (
            name.startswith(TERMINAL_PREFIXES)
            or "exactly once" in str(tool.get("description", "")).lower()
        ):
            terminal.add(name)
    return terminal


class LLMClient:
    def __init__(
        self,
        model: str | None = None,
        settings: Settings | None = None,
        session: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings or Settings.from_env()
        if model:  # explicit override wins over env (back-compatible)
            self.settings = Settings(**{**self.settings.__dict__, "model": model})
        self.model = self.settings.model
        self.mock = self.settings.mock
        self._session = session if session is not None else requests.Session()
        self._sleep = sleep
        self.usage: dict[str, int] = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    def close(self) -> None:
        close = getattr(self._session, "close", None)
        if callable(close):
            close()

    # ------------------------------------------------------------------ http
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.settings.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://localhost/ai-agents",
            "X-Title": "AI Agent Examples",
        }

    def _backoff(self, attempt: int) -> None:
        delay = self.settings.backoff_base_s * (2**attempt)
        delay += random.uniform(0, delay * 0.25) if delay else 0.0
        if delay > 0:
            self._sleep(delay)

    def _post_once(self, payload: dict[str, Any]) -> Any:
        return self._session.post(
            f"{self.settings.base_url}/chat/completions",
            headers=self._headers(),
            json=payload,
            timeout=self.settings.timeout_s,
        )

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST with retries on transient failures + optional 404 fallback."""
        models_tried: list[str] = []
        attempt = 0
        current_model = payload.get("model", self.model)
        while True:
            models_tried.append(str(current_model))
            try:
                resp = self._post_once(payload)
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt < self.settings.max_retries:
                    logger.warning(
                        "transient network error (%s); retry %d/%d",
                        type(exc).__name__,
                        attempt + 1,
                        self.settings.max_retries,
                    )
                    self._backoff(attempt)
                    attempt += 1
                    continue
                raise LLMError(
                    f"Network error calling model {current_model!r} after "
                    f"{attempt + 1} attempt(s): {redact(str(exc)[:300])}"
                ) from exc

            if resp.status_code < 400:
                self.usage["calls"] += 1
                data: dict[str, Any] = resp.json()
                usage = data.get("usage") or {}
                self.usage["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
                self.usage["completion_tokens"] += int(usage.get("completion_tokens") or 0)
                return data

            detail = redact((getattr(resp, "text", "") or "")[:300])
            status = resp.status_code
            if status in RETRYABLE_STATUS and attempt < self.settings.max_retries:
                logger.warning(
                    "HTTP %s from %s; retry %d/%d",
                    status,
                    current_model,
                    attempt + 1,
                    self.settings.max_retries,
                )
                self._backoff(attempt)
                attempt += 1
                continue
            fallback = self.settings.fallback_model
            if status == 404 and fallback and fallback not in models_tried:
                logger.warning(
                    "model %s unavailable (404); trying fallback %s", current_model, fallback
                )
                payload = {**payload, "model": fallback}
                current_model = fallback
                continue
            hint = (
                " Check OPENROUTER_MODEL (and OPENROUTER_FALLBACK_MODEL): free-tier "
                "models are renamed/removed upstream and return 404."
                if status == 404
                else ""
            )
            raise LLMError(
                f"OpenRouter API error {status} for model {current_model!r}: {detail}.{hint}"
            )

    # ------------------------------------------------------------- tool glue
    @staticmethod
    def _to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
                },
            }
            for t in tools
        ]

    # ------------------------------------------------------------------ API
    def complete(self, system: str, user: str, max_tokens: int = 1500) -> str:
        if self.mock:
            return self._mock_text(system, user)
        data = self._post(
            {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "max_tokens": max_tokens,
            }
        )
        try:
            return data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError):
            return ""

    def run_tool_loop(
        self,
        system: str,
        user: str,
        tools: list[dict[str, Any]],
        tool_executor: Callable[[str, dict[str, Any]], str],
        max_turns: int | None = None,
        max_tokens: int = 2000,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Run a tool-use loop. Returns ``(final_text, transcript)`` where each
        transcript entry is ``{"tool", "input", "result"}`` (audit trail)."""
        if self.mock:
            return self._mock_tool_loop(system, user, tools, tool_executor)  # typed below
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        openai_tools = self._to_openai_tools(tools)
        transcript: list[dict[str, Any]] = []
        for _ in range(max_turns or self.settings.max_turns):
            data = self._post(
                {
                    "model": self.model,
                    "messages": messages,
                    "tools": openai_tools,
                    "max_tokens": max_tokens,
                }
            )
            msg = data["choices"][0]["message"]
            if not msg.get("tool_calls"):
                return msg.get("content") or "", transcript
            messages.append(msg)
            for tc in msg["tool_calls"]:
                fn = tc.get("function", {})
                name = fn.get("name", "")
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (json.JSONDecodeError, TypeError):
                    logger.warning("invalid JSON arguments for tool %s", name)
                    args = {}
                result = tool_executor(name, args)
                transcript.append({"tool": name, "input": args, "result": result})
                messages.append(
                    {"role": "tool", "tool_call_id": tc.get("id", ""), "content": str(result)}
                )
        logger.warning("tool loop hit max_turns=%s", max_turns or self.settings.max_turns)
        return "[max_turns reached without final answer]", transcript

    # ------------------------------------------------------------- mock mode
    def _mock_text(self, system: str, user: str) -> str:
        return (
            "[MOCK LLM RESPONSE — set OPENROUTER_API_KEY for real output]\n"
            f"System focus: {system[:120]}...\n"
            f"Given input, a reasonable placeholder analysis/decision was generated."
        )

    def _mock_tool_loop(
        self,
        system: str,
        user: str,
        tools: list[dict[str, Any]],
        tool_executor: Callable[[str, dict[str, Any]], str],
    ) -> tuple[str, list[dict[str, Any]]]:
        """Exercise read-only tools once each; never fake a terminal decision."""
        transcript: list[dict[str, Any]] = []
        terminal = _is_terminal(tools)
        for tool in tools:
            name = tool["name"]
            if name in terminal:
                logger.debug("mock mode: skipping terminal tool %s", name)
                continue
            props = tool.get("input_schema", {}).get("properties", {})
            fake_input: dict[str, Any] = {}
            for key, spec in props.items():
                ptype = spec.get("type") if isinstance(spec, dict) else None
                if ptype == "string":
                    fake_input[key] = ""  # executors substitute context defaults
                elif ptype == "integer":
                    fake_input[key] = 1
                elif ptype == "array":
                    fake_input[key] = []
                else:
                    fake_input[key] = None
            try:
                result = tool_executor(name, fake_input)
            except Exception as exc:  # tool boundary: report, don't crash the run
                logger.warning("mock tool %s failed: %s", name, exc)
                result = f"[mock tool call error: {exc}]"
            transcript.append({"tool": name, "input": fake_input, "result": result})
        final_text = (
            "[MOCK MODE] Ran read-only tools once each for demonstration; "
            "terminal decision tool intentionally not called. "
            "Set OPENROUTER_API_KEY for real reasoning."
        )
        return final_text, transcript


__all__ = ["LLMClient", "LLMError"]
