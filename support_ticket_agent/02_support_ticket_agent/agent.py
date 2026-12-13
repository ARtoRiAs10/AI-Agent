"""
Customer Support Ticket Resolution Agent
=========================================
Given a support ticket, uses search_kb + get_order_status tools to gather
facts, reasons about whether it can resolve directly or must escalate, and
produces either a customer-facing resolution message or an escalation
summary for a human agent.

Run:
    export OPENROUTER_API_KEY=sk-or-v1-...   # optional, omit for mock mode (free key: https://openrouter.ai/keys)
    python agent.py
"""

import argparse
import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

import mock_backend
from llm_client import LLMClient

from ai_agents.observability import configure_logging

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Tool schemas
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "search_kb",
        "description": "Search the customer support knowledge base for relevant "
        "documentation/policy articles.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "get_order_status",
        "description": "Look up the current status, tracking, and history for a customer's order.",
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
    {
        "name": "get_customer_account",
        "description": "Look up account-level info for a customer: tier, refund history, prior "
        "tickets.",
        "input_schema": {
            "type": "object",
            "properties": {"customer_id": {"type": "string"}},
            "required": ["customer_id"],
        },
    },
    {
        "name": "issue_resolution",
        "description": (
            "Finalize the ticket. Call this exactly once, after gathering the facts you need, "
            "with EITHER a direct resolution OR an escalation."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["resolve", "escalate"]},
                "customer_message": {
                    "type": "string",
                    "description": "Required if action=resolve. Friendly, complete message to "
                    "send the customer.",
                },
                "escalation_summary": {
                    "type": "object",
                    "description": "Required if action=escalate.",
                    "properties": {
                        "reason": {"type": "string"},
                        "priority": {"type": "string", "enum": ["low", "medium", "high", "urgent"]},
                        "facts_gathered": {"type": "string"},
                        "suggested_next_step": {"type": "string"},
                    },
                },
            },
            "required": ["action"],
        },
    },
]

SYSTEM_PROMPT = """You are a customer support resolution agent for an e-commerce company.
Given a ticket, gather whatever facts you need (search the KB for policy,
look up order status, look up the account) BEFORE deciding.

Resolve directly yourself only if:
- The answer is clearly covered by KB policy, AND
- It doesn't require a refund/exception outside standard policy, AND
- The customer is not already escalated/angry about a repeat unresolved issue.

Escalate to a human agent if:
- It requires a policy exception, large refund, or judgment call
- The customer has multiple prior related tickets (pattern of failure)
- Information is contradictory or you cannot find enough to be confident
- The customer expresses strong dissatisfaction

Think step by step using the tools, then call issue_resolution exactly once
with your final decision. Be concrete: cite the actual order status / policy
you found, don't hand-wave."""


def make_tool_executor(collected: dict):
    def executor(name, tool_input):
        if name == "search_kb":
            return mock_backend.search_kb(tool_input.get("query") or "")
        if name == "get_order_status":
            return mock_backend.get_order_status(tool_input.get("order_id") or "")
        if name == "get_customer_account":
            return mock_backend.get_customer_account(tool_input.get("customer_id") or "")
        if name == "issue_resolution":
            collected["result"] = tool_input
            return "resolution recorded"
        return f"unknown tool {name}"

    return executor


@dataclass
class Ticket:
    ticket_id: str
    customer_id: str
    order_id: str
    subject: str
    body: str


def resolve_ticket(ticket: Ticket, llm: LLMClient):
    collected = {}
    executor = make_tool_executor(collected)
    user_msg = (
        f"Ticket ID: {ticket.ticket_id}\n"
        f"Customer ID: {ticket.customer_id}\n"
        f"Order ID: {ticket.order_id}\n"
        f"Subject: {ticket.subject}\n"
        f"Body: {ticket.body}\n"
    )
    final_text, transcript = llm.run_tool_loop(SYSTEM_PROMPT, user_msg, TOOLS, executor)

    result = validate_resolution(collected.get("result"), final_text)
    return result, transcript


def validate_resolution(result, final_text: str = "") -> dict:
    """Validate the LLM's decision; anything unusable fails safe to escalate.

    A ``resolve`` without a customer message, or any unknown action, must
    never reach a customer."""

    def _escalate(reason: str) -> dict:
        return {
            "action": "escalate",
            "escalation_summary": {
                "reason": reason,
                "priority": "medium",
                "facts_gathered": final_text or "(none)",
                "suggested_next_step": "Human review required.",
            },
        }

    if not isinstance(result, dict):
        return _escalate("Agent did not produce a structured resolution; failing safe.")
    action = result.get("action")
    if action == "resolve" and str(result.get("customer_message") or "").strip():
        return {"action": "resolve", "customer_message": result["customer_message"]}
    if action == "escalate" and isinstance(result.get("escalation_summary"), dict):
        summary = {
            "reason": "",
            "priority": "medium",
            "facts_gathered": "",
            "suggested_next_step": "Human review required.",
        }
        summary.update(
            {
                k: str(v)
                for k, v in result["escalation_summary"].items()
                if k in summary and v is not None
            }
        )
        if summary["priority"] not in {"low", "medium", "high", "urgent"}:
            summary["priority"] = "medium"
        return {"action": "escalate", "escalation_summary": summary}
    return _escalate(f"Invalid/incomplete agent resolution (action={action!r}); failing safe.")


SAMPLE_TICKETS = [
    Ticket(
        ticket_id="T-1001",
        customer_id="C-500",
        order_id="O-9001",
        subject="Where is my package?",
        body="Hi, I ordered a jacket 10 days ago and it still says 'processing'. Can you "
        "tell me what's going on?",
    ),
    Ticket(
        ticket_id="T-1002",
        customer_id="C-777",
        order_id="O-9002",
        subject="Refund for damaged item, 3rd time this month",
        body="This is the THIRD time I've had to contact you about a broken item this month. "
        "I want a full refund and I'm considering disputing the charge with my bank.",
    ),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Customer support ticket resolution agent")
    parser.add_argument(
        "-o", "--output", default="tickets_result.json", help="where to write the JSON results"
    )
    args = parser.parse_args(argv)
    configure_logging()
    try:
        llm = LLMClient()
        all_results = []
        for t in SAMPLE_TICKETS:
            logger.info("Ticket %s: %s", t.ticket_id, t.subject)
            result, transcript = resolve_ticket(t, llm)
            print(json.dumps({"ticket_id": t.ticket_id, "resolution": result}, indent=2))
            all_results.append(
                {
                    "ticket_id": t.ticket_id,
                    "customer_id": t.customer_id,
                    "order_id": t.order_id,
                    "subject": t.subject,
                    "body": t.body,
                    "tool_calls": [x["tool"] for x in transcript],
                    "resolution": result,
                }
            )
    except Exception as exc:  # provider failure: clean exit, no traceback
        print(f"error: ticket resolution failed: {exc}", file=sys.stderr)
        return 2
    Path(args.output).write_text(json.dumps(all_results, indent=2), encoding="utf-8")
    print(f"\n[saved] {args.output} (used by dashboard.py)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
