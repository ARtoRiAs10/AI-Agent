"""
Code Review Agent
==================
Takes a GitHub PR diff, autonomously decides which changed files need a deep
investigation (with tool calls to fetch extra file context) vs a quick pass,
reasons step by step about bugs / security / style, and outputs structured
inline review comments with severity levels.

Run:
    export OPENROUTER_API_KEY=sk-or-v1-...   # optional, omit to run in mock mode (free key: https://openrouter.ai/keys)
    python agent.py sample_pr.diff
"""

import argparse
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import mock_repo
from github_repo import GitHubRepoBackend
from llm_client import LLMClient

from ai_agents.config import Settings
from ai_agents.observability import configure_logging

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 1. Diff parsing
# ---------------------------------------------------------------------------


@dataclass
class FileDiff:
    path: str
    hunks: list = field(default_factory=list)  # raw hunk text blocks
    added_lines: int = 0
    removed_lines: int = 0
    raw: str = ""


_DIFF_PATH_RE = re.compile(r"b/(\S+)$")


def parse_unified_diff(diff_text: str):
    """Very small unified-diff parser: splits into per-file diffs and counts
    added/removed lines (used for the triage heuristic)."""
    files = []
    current = None
    parts: list[str] = []

    def _close() -> None:
        if current is not None:
            current.raw = "".join(parts)
            files.append(current)

    for line in diff_text.splitlines():
        if line.startswith("diff --git"):
            _close()
            m = _DIFF_PATH_RE.search(line)
            current = FileDiff(path=m.group(1) if m else "unknown")
            parts.clear()
        if current is None:
            continue
        parts.append(line + "\n")
        if line.startswith("+") and not line.startswith("+++"):
            current.added_lines += 1
        elif line.startswith("-") and not line.startswith("---"):
            current.removed_lines += 1
    _close()
    return files


# ---------------------------------------------------------------------------
# 2. Triage heuristic — decide quick pass vs deep investigation
# ---------------------------------------------------------------------------

SENSITIVE_PATTERNS = [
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
# Plain-token substring scans (C-speed ``in`` on a lowered copy, short-circuit
# via ``any``) instead of 16 regex searches per file: measured ~99% faster on
# benign (no-match) files — see BENCHMARKS.md. SENSITIVE_PATTERNS above is
# kept for backwards compatibility; tokens are the same list unescaped.
SENSITIVE_TOKENS = [p.replace("\\(", "(") for p in SENSITIVE_PATTERNS]
SOURCE_EXTENSIONS = (".py", ".js", ".ts", ".go", ".java", ".rb")


def needs_deep_investigation(fd: FileDiff) -> bool:
    size_signal = (fd.added_lines + fd.removed_lines) > 40
    lowered = fd.raw.lower()
    sensitive_signal = any(token in lowered for token in SENSITIVE_TOKENS)
    extension_signal = fd.path.endswith(SOURCE_EXTENSIONS)
    return extension_signal and (size_signal or sensitive_signal)


VALID_SEVERITIES = {"blocker", "high", "medium", "low", "nit"}
VALID_CATEGORIES = {"bug", "security", "style", "performance", "maintainability"}


def sanitize_comments(comments) -> tuple[list, int]:
    """Validate LLM-supplied comments against the declared schema.

    Returns ``(clean, dropped_count)``; invalid entries are dropped (and
    counted in the report) instead of propagating to dashboards/PRs."""
    clean, dropped, seen = [], 0, set()
    for c in comments or []:
        if (
            isinstance(c, dict)
            and c.get("severity") in VALID_SEVERITIES
            and c.get("category") in VALID_CATEGORIES
            and isinstance(c.get("comment"), str)
            and c["comment"].strip()
        ):
            entry = {
                "line_hint": str(c.get("line_hint", "")),
                "severity": c["severity"],
                "category": c["category"],
                "comment": c["comment"],
            }
            key = tuple(entry.values())
            if key in seen:  # models sometimes submit the same comment twice
                dropped += 1
                continue
            seen.add(key)
            clean.append(entry)
        else:
            dropped += 1
    return clean, dropped


# ---------------------------------------------------------------------------
# 3. Tools available to the deep-investigation agent
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "get_file_content",
        "description": "Fetch the full current content of a file in the repository, for context "
        "beyond the diff hunk.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Repo-relative file path"}},
            "required": ["path"],
        },
    },
    {
        "name": "get_file_blame_summary",
        "description": "Get a short history summary (recent authors/commits) for a file, useful "
        "to judge risk of touching shared/critical code.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "search_repo",
        "description": "Search the repository for a symbol/string (e.g. to find all callers of a "
        "changed function).",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "submit_review_comments",
        "description": "Submit the final structured list of inline review comments for this file. "
        "Call this exactly once when your analysis is complete.",
        "input_schema": {
            "type": "object",
            "properties": {
                "comments": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "line_hint": {
                                "type": "string",
                                "description": "line number or nearby code snippet",
                            },
                            "severity": {
                                "type": "string",
                                "enum": ["blocker", "high", "medium", "low", "nit"],
                            },
                            "category": {
                                "type": "string",
                                "enum": [
                                    "bug",
                                    "security",
                                    "style",
                                    "performance",
                                    "maintainability",
                                ],
                            },
                            "comment": {"type": "string"},
                        },
                        "required": ["line_hint", "severity", "category", "comment"],
                    },
                }
            },
            "required": ["comments"],
        },
    },
]


def make_repo_backend(settings=None):
    """Real GitHub backend when GITHUB_REPO is configured, else the mock.

    Both expose get_file_content / get_blame_summary / search_repo."""
    settings = settings or Settings.from_env()
    if settings.github_repo:
        logger.info("code-review backend: github:%s", settings.github_repo)
        return GitHubRepoBackend(
            settings.github_repo,
            token=settings.github_token,
            api_base=settings.github_api_base,
            timeout_s=min(settings.timeout_s, 30.0),
        )
    logger.info("code-review backend: mock (set GITHUB_REPO for real GitHub context)")
    return mock_repo


def make_tool_executor(path: str, collected: list, repo=None):
    backend = repo if repo is not None else mock_repo

    def executor(name, tool_input):
        if name == "get_file_content":
            return backend.get_file_content(tool_input.get("path") or path)
        if name == "get_file_blame_summary":
            return backend.get_blame_summary(tool_input.get("path") or path)
        if name == "search_repo":
            return backend.search_repo(tool_input.get("query") or "")
        if name == "submit_review_comments":
            collected.extend(tool_input.get("comments", []))
            return "ok, comments recorded"
        return f"unknown tool {name}"

    return executor


DEEP_SYSTEM_PROMPT = """You are a senior code reviewer AI. You have been given the diff for ONE file
from a pull request. Investigate as deeply as needed using the available tools
(fetch full file content, check blame/history, search the repo for callers)
before forming an opinion — don't guess about code you haven't looked at.

Reason step by step about:
1. Correctness bugs (off-by-one, null/None handling, race conditions, wrong logic)
2. Security vulnerabilities (injection, auth bypass, unsafe deserialization,
   secrets in code, missing input validation)
3. Style / maintainability violations relative to the rest of the codebase

When you are done, call submit_review_comments exactly once with the full
structured list of findings (can be empty if the file is clean). Only flag
real, specific issues tied to lines in the diff — do not pad with generic
advice."""

QUICK_SYSTEM_PROMPT = """You are a code reviewer AI doing a QUICK PASS over a small,
low-risk diff hunk.
Do not use tools. Just read the diff and flag anything clearly wrong (bugs,
obvious style issues). Respond with ONLY a JSON array of objects with keys:
line_hint, severity (blocker/high/medium/low/nit), category
(bug/security/style/performance/maintainability), comment. If nothing is
wrong, respond with []."""


def review_file_deep(llm: LLMClient, fd: FileDiff, repo=None):
    collected = []
    executor = make_tool_executor(fd.path, collected, repo=repo)
    user_msg = f"File: {fd.path}\n\nDiff:\n{fd.raw}"
    final_text, transcript = llm.run_tool_loop(DEEP_SYSTEM_PROMPT, user_msg, TOOLS, executor)
    return collected, transcript


def review_file_quick(llm: LLMClient, fd: FileDiff):
    user_msg = f"File: {fd.path}\n\nDiff:\n{fd.raw}"
    text = llm.complete(QUICK_SYSTEM_PROMPT, user_msg)
    try:
        start = text.index("[")
        end = text.rindex("]") + 1
        return json.loads(text[start:end])
    except Exception:
        return []


# ---------------------------------------------------------------------------
# 4. Orchestration
# ---------------------------------------------------------------------------


def review_pr(diff_text: str, llm: LLMClient | None = None, repo=None):
    llm = llm or LLMClient()
    if repo is None:
        repo = make_repo_backend(getattr(llm, "settings", None))
    files = parse_unified_diff(diff_text)
    repo_label = getattr(repo, "repo", None)
    report = {
        "files": [],
        "dropped_invalid_comments": 0,
        "llm_usage": None,
        "repo_backend": f"github:{repo_label}" if repo_label else "mock",
    }

    for fd in files:
        deep = needs_deep_investigation(fd)
        mode = "deep_investigation" if deep else "quick_pass"
        logger.info(
            "[triage] %s: +%d/-%d lines -> %s", fd.path, fd.added_lines, fd.removed_lines, mode
        )

        if deep:
            comments, transcript = review_file_deep(llm, fd, repo=repo)
            tool_calls = [t["tool"] for t in transcript]
        else:
            comments = review_file_quick(llm, fd)
            tool_calls = []

        comments, dropped = sanitize_comments(comments)
        report["dropped_invalid_comments"] += dropped
        report["files"].append(
            {
                "path": fd.path,
                "review_mode": mode,
                "tool_calls_made": tool_calls,
                "comments": comments,
            }
        )

    report["llm_usage"] = dict(llm.usage)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI code-review agent for a PR diff")
    parser.add_argument(
        "diff",
        nargs="?",
        default="sample_pr.diff",
        help="path to a unified diff (default: sample_pr.diff)",
    )
    parser.add_argument(
        "-o", "--output", default="review_result.json", help="where to write the JSON report"
    )
    args = parser.parse_args(argv)
    configure_logging()
    try:
        diff_text = Path(args.diff).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"error: cannot read diff {args.diff!r}: {exc}", file=sys.stderr)
        return 2
    try:
        result = review_pr(diff_text)
    except Exception as exc:  # LLM/provider failure: clean exit, no traceback
        print(f"error: review failed: {exc}", file=sys.stderr)
        return 2
    Path(args.output).write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    print(f"\n[saved] {args.output} (used by dashboard.py)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
