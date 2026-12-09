"""Benchmark arms: each returns system-prompt text, or None for baseline."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / ".research"

TERSE = "Answer concisely."
YAGNI = "Follow YAGNI principles, and prefer the smallest change that fully solves the task."


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4 :].lstrip("\n")
    return text


def maximizer_text() -> str:
    return _strip_frontmatter(_read(ROOT / "skills" / "maximizer" / "SKILL.md"))


def caveman_text() -> str:
    env = os.environ.get("CAVEMAN_SKILL")
    path = Path(env) if env else RESEARCH / "caveman" / "skills" / "caveman" / "SKILL.md"
    if not path.exists():
        raise FileNotFoundError(
            f"caveman skill not found at {path}; set CAVEMAN_SKILL or clone into .research/"
        )
    return _strip_frontmatter(_read(path))


def ponytail_text() -> str:
    env = os.environ.get("PONYTAIL_SKILL")
    path = Path(env) if env else RESEARCH / "ponytail" / "skills" / "ponytail" / "SKILL.md"
    if not path.exists():
        raise FileNotFoundError(
            f"ponytail skill not found at {path}; set PONYTAIL_SKILL or clone into .research/"
        )
    return _strip_frontmatter(_read(path))


ARMS = {
    "baseline": lambda: None,
    "terse": lambda: TERSE,
    "yagni": lambda: YAGNI,
    "maximizer": maximizer_text,
    "caveman": caveman_text,
    "ponytail": ponytail_text,
}

DEFAULT_ARMS = ["baseline", "terse", "maximizer"]
COMPARE_ARMS = ["baseline", "terse", "maximizer", "caveman", "ponytail"]
