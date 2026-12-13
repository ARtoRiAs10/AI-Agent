"""Tiny ``ai-agents-version`` entry point (proves the installed package runs)."""

from __future__ import annotations

import ai_agents


def main() -> None:
    print(f"ai-agents {ai_agents.__version__}")


if __name__ == "__main__":
    main()
