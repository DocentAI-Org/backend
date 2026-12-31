"""Prompts live in app/prompts/<language>/ so other languages can be added (FR-055)."""

import re
from functools import lru_cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


@lru_cache
def load_prompt(name: str, language: str = "es") -> str:
    return (PROMPTS_DIR / language / f"{name}.md").read_text(encoding="utf-8")


@lru_cache
def load_labels(name: str, language: str = "es") -> dict[str, str]:
    """Reads `key: value` lines, e.g. the wording of each tutor setting."""
    labels: dict[str, str] = {}
    for line in load_prompt(name, language).splitlines():
        key, sep, value = line.partition(":")
        if sep:
            labels[key.strip()] = value.strip()
    return labels


# The blocks that delimit data in the prompts.
PROMPT_TAGS = (
    "material",
    "fragmento",
    "pregunta",
    "preguntas",
    "enunciado",
    "respuesta",
    "error",
    "tema",
    "temas",
    "tipo",
    "tipos_de_error",
    "instrucciones_profesor",
)
_TAG_NAME = rf"(?:{'|'.join(PROMPT_TAGS)})(?![\w-])"
_TAG_START = re.compile(
    rf"<(?=\s*/\s*{_TAG_NAME}|{_TAG_NAME}(?:\s+\w[^<>]*|\s*/?)>)", re.IGNORECASE
)
_CLOSING_QUOTE = re.compile(r'"(?=\s*/?>|\s+[\w-]+\s*=)')


def as_data(text: str) -> str:
    """Uploaded or typed text for a prompt, unable to close or forge its blocks
    (AGENTS.md V); any other text, HTML or code stays as it is."""
    return _TAG_START.sub("‹", text)


def as_attribute(text: str) -> str:
    return _CLOSING_QUOTE.sub("'", as_data(text))
