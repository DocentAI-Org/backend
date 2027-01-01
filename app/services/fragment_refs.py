"""Removes the references to fragments ("F1") that only the prompt uses."""

import re
import unicodedata

# Small models write "F1" in the text despite the prompt; students only see citations.
# Only explicit references: a bare "F1" may be a force, a generation, a cell or a key.
_REFS = r"F[0-9]{1,3}(?:\s*(?:,|y|e)\s*F[0-9]{1,3})*\b(?!:\w|\s*[=+*/])"
_FRAGMENTS = r"(?:(?:el|los)\s+)?(?:fragmentos?\s+)?"
_REF_CLEANUP = [
    (
        re.compile(
            r"(?:^|\s+|(?<=[^\w\s\\]))"
            rf"[(\[]\s*(?:(?i:ver|véase|según)\s+)?{_FRAGMENTS}{_REFS}\s*[)\]]"
        ),
        "",
    ),
    (re.compile(rf"\s*[;,]?\s*\b(?i:ver|véase)\s+{_FRAGMENTS}{_REFS}"), ""),
    (re.compile(rf"\b((?:[Ee]|[Dd]e|[Aa])l)\s+fragmento\s+{_REFS}"), r"\1 material"),
    (re.compile(rf"\b([Ff]ragmentos?)\s+{_REFS}"), r"\1 del material"),
    (
        re.compile(rf"\b((?i:según|como (?:dice|indica|explica|muestra)))\s+{_REFS}"),
        r"\1 el material",
    ),
]
# "F1" as material and formulas write it: F1, F_1, F_{1}, F₁ (once normalised).
_NAME = re.compile(r"(?<![^\W_])F_?\{?([0-9]{1,3})(?![0-9])")


def _names(text: str) -> set[str]:
    return set(_NAME.findall(unicodedata.normalize("NFKC", text)))


def without_fragment_refs(text: str, content: str = "") -> str:
    """The text without references to fragments. An "F1" that the content given to the
    model names, or that the text also uses on its own, is not one."""
    rest = text
    for pattern, _ in _REF_CLEANUP:
        rest = pattern.sub("", rest)
    own = _names(content) | _names(rest)
    for pattern, replacement in _REF_CLEANUP:
        text = pattern.sub(
            lambda m, new=replacement: (
                m.group(0) if _names(m.group(0)) & own else m.expand(new)
            ),
            text,
        )
    return text.strip()
