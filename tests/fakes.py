"""Fake transport/session + scripted LLM for deterministic tests (no network)."""

from __future__ import annotations

import json


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text or json.dumps(self._payload)

    def json(self):
        return self._payload


class FakeSession:
    """Returns queued responses (or raises queued exceptions); records calls."""

    def __init__(self, queue):
        self.queue = list(queue)
        self.calls = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        pass


def ok_response(content="hello", usage=None):
    return FakeResponse(
        200,
        {
            "choices": [{"message": {"content": content}}],
            "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5},
        },
    )


def tool_response(name, args, content=None):
    return FakeResponse(
        200,
        {
            "choices": [
                {
                    "message": {
                        "content": content,
                        "tool_calls": [
                            {"id": "1", "function": {"name": name, "arguments": json.dumps(args)}}
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        },
    )
