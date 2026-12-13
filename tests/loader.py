"""Load each agent.py under a unique module name (all three are named agent.py)."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_agent(unique_name: str, folder: str):
    path = ROOT / folder / "agent.py"
    spec = importlib.util.spec_from_file_location(unique_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
