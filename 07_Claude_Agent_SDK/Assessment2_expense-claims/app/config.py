"""Settings from the environment and an optional .env file in the project folder.

No extra dependency: the .env file is read by a small parser. Real environment variables win.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "claude-haiku-5-5"  # cheap model for development; set EXPENSE_MODEL to change


class ConfigError(RuntimeError):
    pass


def load_dotenv(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Settings:
    root: Path
    data_dir: Path
    model: Optional[str]
    max_turns: int
    max_budget_usd: float

    @classmethod
    def from_env(cls, root: Path = ROOT) -> "Settings":
        load_dotenv(root / ".env")
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise ConfigError("ANTHROPIC_API_KEY is not set. Copy .env.example to .env and add your key.")
        try:
            max_turns = int(os.environ.get("EXPENSE_MAX_TURNS", "20"))
            max_budget = float(os.environ.get("EXPENSE_MAX_BUDGET_USD", "0.50"))
        except ValueError as exc:
            raise ConfigError(f"EXPENSE_MAX_TURNS / EXPENSE_MAX_BUDGET_USD must be numbers: {exc}") from None
        if max_turns < 1 or max_budget <= 0:
            raise ConfigError("EXPENSE_MAX_TURNS must be at least 1 and EXPENSE_MAX_BUDGET_USD above 0")
        return cls(
            root=root,
            data_dir=root / "data",
            model=os.environ.get("EXPENSE_MODEL", DEFAULT_MODEL),
            max_turns=max_turns,
            max_budget_usd=max_budget,
        )
