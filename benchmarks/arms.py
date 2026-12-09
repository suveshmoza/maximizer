"""Benchmark arms: each returns system-prompt text, or None for baseline."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / ".research"

TERSE = "Answer concisely."
YAGNI = "Follow YAGNI principles, and prefer the smallest change that fully solves the task."
EXTERNAL_SKILLS = {
    "caveman": "https://github.com/JuliusBrussee/caveman.git",
    "ponytail": "https://github.com/DietrichGebert/ponytail.git",
}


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


def _external_skill_path(name: str) -> Path:
    override = os.environ.get(f"{name.upper()}_SKILL")
    return Path(override) if override else RESEARCH / name / "skills" / name / "SKILL.md"


def _external_skill_text(name: str) -> str:
    path = _external_skill_path(name)
    if not path.is_file():
        raise FileNotFoundError(
            f"{name} skill not found at {path}. Run python3 -m benchmarks.run --setup "
            f"or set {name.upper()}_SKILL to a SKILL.md file."
        )
    return _strip_frontmatter(_read(path))


def setup_external_skills() -> None:
    for name, url in EXTERNAL_SKILLS.items():
        path = _external_skill_path(name)
        checkout = RESEARCH / name
        override = f"{name.upper()}_SKILL"
        if not path.is_file():
            if os.environ.get(override):
                raise FileNotFoundError(f"{override} points to a missing skill file at {path}.")
            if checkout.exists():
                raise FileNotFoundError(
                    f"{checkout} exists but {path} is missing. Set {override} to a SKILL.md file."
                )
            RESEARCH.mkdir(parents=True, exist_ok=True)
            try:
                subprocess.run(["git", "clone", "--depth", "1", url, str(checkout)], check=True)
            except subprocess.CalledProcessError as exc:
                raise RuntimeError(f"Could not clone {name}. See the Git error above.") from exc
        _external_skill_text(name)
        print(f"{name} ready at {path}")


ARMS = {
    "baseline": lambda: None,
    "terse": lambda: TERSE,
    "yagni": lambda: YAGNI,
    "maximizer": maximizer_text,
    "caveman": lambda: _external_skill_text("caveman"),
    "ponytail": lambda: _external_skill_text("ponytail"),
}

DEFAULT_ARMS = ["baseline", "terse", "maximizer"]
COMPARE_ARMS = ["baseline", "terse", "maximizer", "caveman", "ponytail"]
